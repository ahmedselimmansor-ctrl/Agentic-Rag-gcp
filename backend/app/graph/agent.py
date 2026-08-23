"""The agent.

**Where generation lives, and why.** The compiled graph covers everything up to
and including prompt assembly, then `run_agent` drives token streaming outside
it. LangGraph's `stream` surfaces state updates per node, not tokens from within
a node, so putting generation inside would mean buffering the whole answer and
losing the streaming UX. Splitting it keeps the routing declarative and the
token path direct.

The genuinely agentic part is the conditional edge after `grade`: retrieval is
scored, and weak or empty evidence reroutes through a web search before the
prompt is built (corrective RAG).

    memory -> rewrite -> retrieve -> grade -┬-> web -> augment -> [stream]
                                            └-> augment -> [stream]
"""

import json
import time
from collections.abc import Callable, Iterator

from langgraph.graph import END, START, StateGraph
from sqlalchemy.orm import Session

from app.core.ids import new_id
from app.core.logging import get_logger, request_id_var
from app.graph.nodes import (
    node_augment,
    node_grade,
    node_memory,
    node_retrieve,
    node_rewrite,
    node_web,
    route_after_grade,
)
from app.graph.state import AgentState
from app.models.trace import Trace
from app.services.generation import (
    GenerationError,
    build_messages,
    complete_after_tools,
    stream_completion,
)
from app.services.memory import extract_facts, persist_long_term
from app.services.web_search import WebSearchError, web_search

log = get_logger(__name__)

MAX_TOOL_ROUNDS = 2
_TRACE_CONTENT_LIMIT = 2000


def compile_graph(db: Session):
    graph = StateGraph(AgentState)
    graph.add_node("memory", lambda s: node_memory(db, s))
    graph.add_node("rewrite", node_rewrite)
    graph.add_node("retrieve", lambda s: node_retrieve(db, s))
    graph.add_node("grade", node_grade)
    graph.add_node("web", node_web)
    graph.add_node("augment", node_augment)

    graph.add_edge(START, "memory")
    graph.add_edge("memory", "rewrite")
    graph.add_edge("rewrite", "retrieve")
    graph.add_edge("retrieve", "grade")
    graph.add_conditional_edges("grade", route_after_grade, {"web": "web", "augment": "augment"})
    graph.add_edge("web", "augment")
    graph.add_edge("augment", END)
    return graph.compile()


def run_agent(
    db: Session,
    state: AgentState,
    is_disconnected: Callable[[], bool] | None = None,
) -> Iterator[dict]:
    """Run the pipeline and stream the answer.

    `is_disconnected` is polled between tokens; when the client goes away we stop
    generating instead of paying for output nobody will read.
    """
    started = time.perf_counter()
    state.setdefault("tools_used", [])
    state.setdefault("degraded", False)
    disconnected = is_disconnected or (lambda: False)

    merged: AgentState = dict(state)
    try:
        for update in compile_graph(db).stream(state, stream_mode="updates"):
            for node, payload in update.items():
                if payload:
                    merged = {**merged, **payload}
                yield from _node_events(node, merged)
    except Exception as exc:
        # The pipeline should absorb its own failures; reaching here means a
        # framework-level problem, so answer without context rather than 500.
        log.exception("agent pipeline failed")
        merged.setdefault("augmented", merged.get("query", ""))
        yield {"type": "status", "content": "context pipeline failed; answering without retrieval"}
        merged["retrieve_error"] = str(exc)[:500]

    if disconnected():
        log.info("client disconnected before generation; skipping")
        return

    generation_started = time.perf_counter()
    messages = build_messages(
        merged.get("history") or [],
        merged.get("augmented") or merged["query"],
        merged.get("summary") or "",
    )

    answer_parts: list[str] = []
    tokens_in = tokens_out = 0
    error = ""

    try:
        for event in _generate(messages, merged, disconnected):
            if event["type"] == "token":
                answer_parts.append(event["content"])
                yield event
            elif event["type"] == "usage":
                tokens_in += event["tokens_in"]
                tokens_out += event["tokens_out"]
            elif event["type"] != "end":
                yield event
    except GenerationError as exc:
        error = str(exc)
        log.error("generation failed", extra={"error": error})
        yield {"type": "error", "content": error}

    answer = "".join(answer_parts)
    merged["answer"] = answer
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    generation_ms = int((time.perf_counter() - generation_started) * 1000)

    _persist_memories(db, merged, answer)
    _persist_trace(db, merged, answer, elapsed_ms, generation_ms, tokens_in, tokens_out, error)

    yield {
        "type": "done",
        "latency_ms": elapsed_ms,
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "tools": merged.get("tools_used") or [],
        "degraded": bool(merged.get("degraded")),
        "retrieval_grade": merged.get("retrieval_grade", ""),
    }


def _node_events(node: str, merged: AgentState) -> Iterator[dict]:
    """Translate node completions into client-visible progress events."""
    if node == "memory":
        yield {"type": "status", "content": "recalling context"}
    elif node == "rewrite" and merged.get("rewritten"):
        yield {"type": "status", "content": f"searching for: {merged['search_query']}"}
    elif node == "retrieve":
        if merged.get("retrieve_error"):
            yield {"type": "status", "content": f"retrieval degraded: {merged['retrieve_error']}"}
        yield {"type": "sources", "sources": merged.get("passages") or []}
    elif node == "grade":
        grade = merged.get("retrieval_grade")
        if grade in {"weak", "empty"}:
            yield {"type": "status", "content": "local matches were thin; checking the web"}
    elif node == "web" and merged.get("web_results"):
        yield {
            "type": "tool",
            "name": "web_search",
            "status": "done",
            "reason": merged.get("web_reason", ""),
            "results": merged["web_results"],
        }


def _generate(
    messages: list[dict], merged: AgentState, disconnected: Callable[[], bool]
) -> Iterator[dict]:
    """Stream, servicing tool calls, bounded by MAX_TOOL_ROUNDS."""
    enable_tools = bool(merged.get("web_search_enabled"))

    for round_index in range(MAX_TOOL_ROUNDS + 1):
        pending: list[dict] = []
        last_round = round_index == MAX_TOOL_ROUNDS

        stream = (
            complete_after_tools(messages)
            if round_index and last_round
            else stream_completion(messages, enable_tools=enable_tools and not last_round)
        )
        for event in stream:
            if event["type"] == "token" and disconnected():
                log.info("client disconnected mid-stream; stopping generation")
                return
            if event["type"] == "tool_calls":
                pending = event["calls"]
                continue
            yield event

        if not pending:
            return
        yield from _run_tools(messages, pending, merged, disconnected)
        if disconnected():
            return


def _run_tools(
    messages: list[dict],
    calls: list[dict],
    merged: AgentState,
    disconnected: Callable[[], bool],
) -> Iterator[dict]:
    """Execute tool calls and append results in the shape the API expects."""
    messages.append(
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": call.get("id") or f"call_{i}",
                    "type": "function",
                    "function": {
                        "name": call.get("name") or "web_search",
                        "arguments": call.get("arguments") or "{}",
                    },
                }
                for i, call in enumerate(calls)
            ],
        }
    )

    for i, call in enumerate(calls):
        name = call.get("name") or "web_search"
        call_id = call.get("id") or f"call_{i}"
        try:
            args = json.loads(call.get("arguments") or "{}")
            if not isinstance(args, dict):
                args = {}
        except json.JSONDecodeError:
            args = {}
        query = str(args.get("query") or merged.get("search_query") or merged["query"])[:500]

        yield {"type": "tool", "name": name, "status": "running", "query": query}
        if disconnected():
            return

        if name != "web_search":
            results = [{"title": f"unknown tool '{name}'", "url": "", "snippet": ""}]
        else:
            try:
                results = web_search(query)
            except WebSearchError as exc:
                results = [{"title": "web search failed", "url": "", "snippet": str(exc)[:300]}]

        merged.setdefault("tools_used", []).append(name)
        messages.append(
            {
                "role": "tool",
                "tool_call_id": call_id,
                "content": json.dumps(results, ensure_ascii=False)[:8000],
            }
        )
        yield {"type": "tool", "name": name, "status": "done", "results": results}


def _persist_memories(db: Session, merged: AgentState, answer: str) -> None:
    if not answer:
        return
    try:
        facts = extract_facts(merged["query"], answer)
        if persist_long_term(db, merged["user_id"], merged["conversation_id"], facts):
            db.commit()
    except Exception:
        log.warning("could not persist long-term memory", exc_info=True)
        db.rollback()


def _persist_trace(
    db: Session,
    merged: AgentState,
    answer: str,
    elapsed_ms: int,
    generation_ms: int,
    tokens_in: int,
    tokens_out: int,
    error: str,
) -> None:
    try:
        db.add(
            Trace(
                id=new_id(),
                user_id=merged["user_id"],
                conversation_id=merged["conversation_id"],
                request_id=request_id_var.get() or "",
                query=merged["query"],
                rewritten_query=merged.get("search_query", "") if merged.get("rewritten") else "",
                retrieved={"hits": _safe_hits(merged.get("retrieved") or [])},
                reranked={"passages": merged.get("passages") or []},
                augmented_prompt=merged.get("augmented") or "",
                answer=answer,
                tools_used={"tools": merged.get("tools_used") or []},
                latency_ms=elapsed_ms,
                retrieval_ms=merged.get("retrieval_ms", 0),
                generation_ms=generation_ms,
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                score=merged.get("retrieval_score"),
                degraded=bool(merged.get("degraded")),
                error=error[:1000],
            )
        )
        db.commit()
    except Exception:
        log.warning("could not persist trace", exc_info=True)
        db.rollback()


def _safe_hits(hits: list) -> list[dict]:
    out = []
    for hit in hits:
        if not isinstance(hit, dict):
            continue
        out.append(
            {
                "id": hit.get("id"),
                "document_id": hit.get("document_id"),
                "filename": hit.get("filename"),
                "content": (hit.get("content") or "")[:_TRACE_CONTENT_LIMIT],
                "matched_by": hit.get("matched_by"),
                "score": float(
                    hit.get("rerank_score")
                    if hit.get("rerank_score") is not None
                    else hit.get("score") or 0.0
                ),
            }
        )
    return out
