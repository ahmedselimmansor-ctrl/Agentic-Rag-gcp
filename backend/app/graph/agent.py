import json
import time
from collections.abc import Iterator

from langgraph.graph import END, START, StateGraph
from sqlalchemy.orm import Session

from app.core.ids import new_id
from app.graph.nodes import node_augment, node_generate, node_memory, node_retrieve, node_web
from app.graph.state import AgentState
from app.models.trace import Trace
from app.services.generation import build_messages, complete_after_tools, stream_completion
from app.services.memory import extract_facts, persist_long_term
from app.services.web_search import web_search


def compile_graph(db: Session):
    def memory(state: AgentState) -> AgentState:
        return node_memory(db, state)

    def retrieve(state: AgentState) -> AgentState:
        try:
            with db.begin_nested():
                return node_retrieve(db, state)
        except Exception as exc:
            state["retrieved"] = []
            state["passages"] = []
            state["retrieve_error"] = str(exc)
            return state

    def web(state: AgentState) -> AgentState:
        return node_web(state)

    def augment(state: AgentState) -> AgentState:
        return node_augment(state)

    def generate(state: AgentState) -> AgentState:
        return node_generate(state)

    g = StateGraph(AgentState)
    g.add_node("memory", memory)
    g.add_node("retrieve", retrieve)
    g.add_node("web", web)
    g.add_node("augment", augment)
    g.add_node("generate", generate)
    g.add_edge(START, "memory")
    g.add_edge("memory", "retrieve")
    g.add_edge("retrieve", "web")
    g.add_edge("web", "augment")
    g.add_edge("augment", "generate")
    g.add_edge("generate", END)
    return g.compile()


def run_agent(db: Session, state: AgentState) -> Iterator[dict]:
    t0 = time.perf_counter()
    state.setdefault("tools_used", [])
    graph = compile_graph(db)
    merged: AgentState = dict(state)
    for update in graph.stream(state, stream_mode="updates"):
        for node, payload in update.items():
            merged = {**merged, **payload}
            if node == "memory":
                yield {"type": "status", "content": "loading memory"}
            elif node == "retrieve":
                if payload.get("retrieve_error"):
                    yield {"type": "status", "content": f"retrieval skipped: {payload['retrieve_error']}"}
                yield {"type": "sources", "sources": merged.get("passages") or []}
            elif node == "web" and merged.get("web_search_enabled"):
                yield {
                    "type": "tool",
                    "name": "web_search",
                    "status": "done",
                    "results": merged.get("web_results") or [],
                }

    messages = build_messages(merged.get("history") or [], merged.get("augmented") or merged["query"], merged.get("summary") or "")
    answer_parts: list[str] = []
    enable_tools = bool(merged.get("web_search_enabled"))
    pending_tools = None
    try:
        for ev in stream_completion(messages, enable_tools=enable_tools):
            if ev["type"] == "token":
                answer_parts.append(ev["content"])
                yield ev
            elif ev["type"] == "tool_calls":
                pending_tools = ev["calls"]
    except Exception as exc:
        yield {"type": "error", "content": str(exc)}

    if pending_tools:
        messages.append(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": c.get("id") or f"call_{i}",
                        "type": "function",
                        "function": {"name": c.get("name") or "web_search", "arguments": c.get("arguments") or "{}"},
                    }
                    for i, c in enumerate(pending_tools)
                ],
            }
        )
        for call in pending_tools:
            name = call.get("name") or "web_search"
            try:
                args = json.loads(call.get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {"query": merged["query"]}
            yield {"type": "tool", "name": name, "status": "running"}
            try:
                results = web_search(args.get("query") or merged["query"])
            except Exception as exc:
                results = [{"title": "web_search failed", "url": "", "snippet": str(exc)}]
            merged.setdefault("tools_used", []).append(name)
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call.get("id") or "call_0",
                    "content": json.dumps(results, ensure_ascii=False),
                }
            )
            yield {"type": "tool", "name": name, "status": "done", "results": results}
        for ev in complete_after_tools(messages):
            if ev["type"] == "token":
                answer_parts.append(ev["content"])
                yield ev

    answer = "".join(answer_parts)
    merged["answer"] = answer
    try:
        persist_long_term(db, merged["conversation_id"], extract_facts(merged["query"], answer))
    except Exception:
        pass
    elapsed = int((time.perf_counter() - t0) * 1000)
    try:
        db.add(
            Trace(
                id=new_id(),
                conversation_id=merged["conversation_id"],
                query=merged["query"],
                retrieved={"hits": _safe_hits(merged.get("retrieved") or [])},
                reranked={"passages": merged.get("passages") or []},
                augmented_prompt=merged.get("augmented") or "",
                answer=answer,
                latency_ms=elapsed,
            )
        )
        db.commit()
    except Exception:
        db.rollback()
    yield {"type": "done", "latency_ms": elapsed, "tools": merged.get("tools_used") or []}


def _safe_hits(hits: list) -> list[dict]:
    out = []
    for h in hits:
        if not isinstance(h, dict):
            continue
        out.append(
            {
                "id": h.get("id"),
                "document_id": h.get("document_id"),
                "filename": h.get("filename"),
                "content": (h.get("content") or "")[:2000],
                "score": float(h.get("score") or h.get("rerank_score") or 0),
            }
        )
    return out
