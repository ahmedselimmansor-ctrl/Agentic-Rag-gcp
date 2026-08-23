"""Graph nodes.

Each node is a pure-ish `AgentState -> AgentState` step. Nodes never raise: a
failure is recorded in the state and the pipeline continues degraded, because a
partial answer with a warning beats a 500 on a chat turn.
"""

import time

from sqlalchemy.orm import Session

from app.config import settings
from app.core.logging import get_logger
from app.graph.state import AgentState
from app.models.conversation import Conversation
from app.prompts.system import AUGMENT_TEMPLATE, QUERY_REWRITE_PROMPT
from app.services.generation import complete_text
from app.services.memory import load_long_term, load_short_term, maybe_summarize
from app.services.retrieval import passages_from_hits, retrieve_and_rerank
from app.services.web_search import WebSearchError, web_search

log = get_logger(__name__)

GRADE_GOOD = "good"
GRADE_WEAK = "weak"
GRADE_EMPTY = "empty"

# Below this many characters a query carries no context to rewrite against.
_MIN_REWRITE_CHARS = 8


def node_memory(db: Session, state: AgentState) -> AgentState:
    try:
        conversation = db.get(Conversation, state["conversation_id"])
        state["history"] = load_short_term(
            db, state["conversation_id"], exclude_message_id=state.get("current_message_id")
        )
        state["summary"] = maybe_summarize(db, conversation, state["history"]) if conversation else ""
        state["memories"] = load_long_term(
            db, state["user_id"], state["conversation_id"], state["query"]
        )
    except Exception:
        log.warning("memory load failed; continuing without it", exc_info=True)
        db.rollback()
        state.setdefault("history", [])
        state.setdefault("summary", "")
        state.setdefault("memories", [])
    return state


def node_rewrite(state: AgentState) -> AgentState:
    """Resolve pronouns and ellipsis against recent turns.

    "What about its pricing?" retrieves nothing on its own; rewritten against the
    prior turn it becomes a query that actually matches passages.
    """
    query = state["query"]
    state["search_query"] = query
    state["rewritten"] = False

    if not settings.enable_query_rewrite or not settings.generation_configured:
        return state
    history = state.get("history") or []
    if not history or len(query) < _MIN_REWRITE_CHARS:
        return state

    recent = "\n".join(f"{t['role']}: {t['content'][:500]}" for t in history[-4:])
    rewritten = complete_text(
        QUERY_REWRITE_PROMPT.format(history=recent, question=query), max_tokens=120
    )
    # Guard against the model returning an explanation or an empty string
    # instead of a query.
    if rewritten and 3 < len(rewritten) < 500 and "\n" not in rewritten.strip():
        state["search_query"] = rewritten.strip()
        state["rewritten"] = rewritten.strip() != query
        log.info("query rewritten", extra={"original": query[:120], "rewritten": rewritten[:120]})
    return state


def node_retrieve(db: Session, state: AgentState) -> AgentState:
    started = time.perf_counter()
    try:
        outcome = retrieve_and_rerank(
            db,
            state.get("search_query") or state["query"],
            user_id=state["user_id"],
            conversation_id=state["conversation_id"],
            document_ids=state.get("document_ids") or None,
            image_path=state.get("image_path"),
        )
    except Exception as exc:
        log.exception("retrieval failed")
        db.rollback()
        state.update(
            retrieved=[],
            passages=[],
            retrieval_score=0.0,
            retrieval_grade=GRADE_EMPTY,
            retrieve_error=str(exc)[:500],
            retrieval_ms=int((time.perf_counter() - started) * 1000),
        )
        return state

    state.update(
        retrieved=outcome.hits,
        passages=passages_from_hits(outcome.hits),
        retrieval_score=outcome.mean_score,
        dense_count=outcome.dense_count,
        sparse_count=outcome.sparse_count,
        rerank_model=outcome.rerank_model,
        embedding_model=outcome.embedding_model,
        retrieve_error=outcome.error,
        degraded=bool(state.get("degraded")) or outcome.degraded,
        retrieval_ms=int((time.perf_counter() - started) * 1000),
    )
    return state


def node_grade(state: AgentState) -> AgentState:
    """Corrective-RAG grading: is the retrieved context good enough to answer?"""
    passages = state.get("passages") or []
    if not passages:
        state["retrieval_grade"] = GRADE_EMPTY
    elif state.get("retrieval_score", 0.0) < settings.retrieval_grade_threshold:
        state["retrieval_grade"] = GRADE_WEAK
    else:
        state["retrieval_grade"] = GRADE_GOOD

    log.info(
        "retrieval graded",
        extra={
            "grade": state["retrieval_grade"],
            "score": round(state.get("retrieval_score", 0.0), 4),
            "passages": len(passages),
        },
    )
    return state


def route_after_grade(state: AgentState) -> str:
    """Conditional edge: fall back to the web when local evidence is thin."""
    if state.get("web_search_enabled"):
        return "web"
    if settings.enable_corrective_web and state.get("retrieval_grade") in {GRADE_EMPTY, GRADE_WEAK}:
        return "web"
    return "augment"


def node_web(state: AgentState) -> AgentState:
    reason = "user" if state.get("web_search_enabled") else "corrective"
    try:
        results = web_search(state.get("search_query") or state["query"])
    except WebSearchError as exc:
        log.warning("web search failed", extra={"error": str(exc)[:300], "reason": reason})
        state["web_results"] = []
        state["web_reason"] = ""
        return state

    state["web_results"] = results
    state["web_reason"] = reason if results else ""
    if results:
        state.setdefault("tools_used", []).append("web_search")
        log.info("web search complete", extra={"reason": reason, "results": len(results)})
    return state


def node_augment(state: AgentState) -> AgentState:
    passages = [
        f"[{p['n']}] ({p.get('filename') or 'document'}"
        + (f", p.{p['page']}" if p.get("page") else "")
        + f") {p['content']}"
        for p in state.get("passages") or []
    ]
    web = [
        f"[W{i}] {w.get('title')} — {w.get('url')}\n{w.get('snippet')}"
        for i, w in enumerate(state.get("web_results") or [], start=1)
    ]
    memories = state.get("memories") or []

    notes = []
    if state.get("rewritten"):
        notes.append(f"The question was expanded for search as: {state['search_query']}")
    if state.get("web_reason") == "corrective":
        notes.append(
            "Local documents did not contain a strong match, so web results were "
            "added. Prefer document passages where they conflict, and say so."
        )
    if state.get("retrieval_grade") == GRADE_EMPTY and not web:
        notes.append(
            "No supporting context was found. Say so plainly rather than guessing."
        )

    state["augmented"] = AUGMENT_TEMPLATE.format(
        passages="\n\n".join(passages) or "(none)",
        memories="\n".join(f"- {m}" for m in memories) or "(none)",
        web="\n\n".join(web) or "(none)",
        notes="\n".join(f"- {n}" for n in notes) or "(none)",
        question=state["query"],
    )
    return state
