from sqlalchemy.orm import Session

from app.graph.state import AgentState
from app.models.conversation import Conversation
from app.prompts.system import AUGMENT_TEMPLATE
from app.services.memory import load_long_term, load_short_term, maybe_summarize
from app.services.retrieval import passages_from_hits, retrieve_and_rerank
from app.services.web_search import web_search


def node_memory(db: Session, state: AgentState) -> AgentState:
    cid = state["conversation_id"]
    try:
        conv = db.get(Conversation, cid)
        state["history"] = load_short_term(db, cid)
        state["summary"] = maybe_summarize(db, conv, state["history"]) if conv else ""
        state["memories"] = load_long_term(db, cid, state["query"])
    except Exception:
        state.setdefault("history", [])
        state.setdefault("summary", "")
        state.setdefault("memories", [])
    return state


def node_retrieve(db: Session, state: AgentState) -> AgentState:
    hits = retrieve_and_rerank(
        db,
        state["query"],
        conversation_id=state["conversation_id"],
        document_ids=state.get("document_ids") or None,
        image_path=state.get("image_path"),
    )
    state["retrieved"] = hits
    state["passages"] = passages_from_hits(hits)
    return state


def node_web(state: AgentState) -> AgentState:
    if not state.get("web_search_enabled"):
        state["web_results"] = []
        return state
    try:
        state["web_results"] = web_search(state["query"])
        state.setdefault("tools_used", []).append("web_search")
    except Exception:
        state["web_results"] = []
    return state


def node_augment(state: AgentState) -> AgentState:
    passages = []
    for p in state.get("passages") or []:
        passages.append(f"[{p['n']}] ({p.get('filename') or 'doc'}) {p['content']}")
    web = []
    for i, w in enumerate(state.get("web_results") or [], start=1):
        web.append(f"[W{i}] {w.get('title')} — {w.get('url')}\n{w.get('snippet')}")
    mems = state.get("memories") or []
    state["augmented"] = AUGMENT_TEMPLATE.format(
        passages="\n\n".join(passages) or "(none)",
        memories="\n".join(f"- {m}" for m in mems) or "(none)",
        web="\n\n".join(web) or "(none)",
        question=state["query"],
    )
    return state


def node_generate(state: AgentState) -> AgentState:
    state["ready_to_generate"] = True
    return state
