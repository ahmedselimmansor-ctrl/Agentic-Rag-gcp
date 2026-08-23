"""End-to-end chat streaming, rate limits and the agent graph."""

import json

import pytest

from app.graph.nodes import GRADE_EMPTY, GRADE_GOOD, GRADE_WEAK, node_augment, node_grade, route_after_grade
from tests.conftest import auth_header


def parse_sse(body: str) -> list[dict]:
    events = []
    for block in body.split("\n\n"):
        for line in block.splitlines():
            if line.startswith("data: "):
                payload = line[6:]
                if payload == "[DONE]":
                    events.append({"type": "__done__"})
                else:
                    events.append(json.loads(payload))
    return events


def stream(client, tokens, message: str, **extra) -> list[dict]:
    response = client.post(
        "/api/chat/stream",
        headers=auth_header(tokens),
        json={"message": message, **extra},
    )
    assert response.status_code == 200, response.text
    return parse_sse(response.text)


# ── streaming ───────────────────────────────────────────────────────────────


def test_chat_stream_produces_a_complete_event_sequence(client, alice):
    events = stream(client, alice, "What is retrieval augmented generation?")
    kinds = [e["type"] for e in events]

    assert "conversation" in kinds
    assert "sources" in kinds
    assert "token" in kinds
    assert "done" in kinds
    assert kinds[-1] == "__done__"


def test_chat_creates_and_titles_a_conversation(client, alice):
    events = stream(client, alice, "Explain hybrid retrieval please")
    conversation = next(e for e in events if e["type"] == "conversation")
    assert conversation["title"].startswith("Explain hybrid retrieval")

    chats = client.get("/api/chats", headers=auth_header(alice)).json()
    assert len(chats) == 1
    assert chats[0]["id"] == conversation["id"]


def test_chat_persists_both_turns(client, alice):
    events = stream(client, alice, "first question")
    conversation_id = next(e for e in events if e["type"] == "conversation")["id"]

    messages = client.get(
        f"/api/chats/{conversation_id}/messages", headers=auth_header(alice)
    ).json()
    assert [m["role"] for m in messages] == ["user", "assistant"]
    assert messages[0]["content"] == "first question"
    assert messages[1]["content"]


def test_offline_answer_is_labelled_not_faked(client, alice):
    """Without a generation key the reply must announce itself as offline."""
    events = stream(client, alice, "anything at all")
    answer = "".join(e["content"] for e in events if e["type"] == "token")
    assert "Offline mode" in answer


def test_done_event_carries_token_accounting(client, alice):
    events = stream(client, alice, "count my tokens")
    done = next(e for e in events if e["type"] == "done")
    assert done["tokens_in"] > 0
    assert done["tokens_out"] > 0
    assert "latency_ms" in done


def test_trace_is_written_with_metrics(client, alice):
    stream(client, alice, "trace this turn")
    traces = client.get("/api/traces", headers=auth_header(alice)).json()
    assert len(traces) == 1
    assert traces[0]["query"] == "trace this turn"
    assert traces[0]["latency_ms"] >= 0
    assert traces[0]["tokens_out"] > 0


def test_second_turn_reuses_the_conversation(client, alice):
    first = stream(client, alice, "first")
    conversation_id = next(e for e in first if e["type"] == "conversation")["id"]

    stream(client, alice, "second", conversation_id=conversation_id)
    messages = client.get(
        f"/api/chats/{conversation_id}/messages", headers=auth_header(alice)
    ).json()
    assert len(messages) == 4


def test_cannot_stream_into_another_users_conversation(client, alice, bob):
    conversation_id = client.post("/api/chats", headers=auth_header(alice)).json()["id"]
    response = client.post(
        "/api/chat/stream",
        headers=auth_header(bob),
        json={"message": "hijack", "conversation_id": conversation_id},
    )
    assert response.status_code == 404


# ── limits ──────────────────────────────────────────────────────────────────


def test_chat_rate_limit_returns_429(client, alice, monkeypatch):
    from app.api.deps import chat_limiter

    monkeypatch.setattr(chat_limiter, "capacity", 2)
    chat_limiter.reset()

    statuses = [
        client.post(
            "/api/chat/stream", headers=auth_header(alice), json={"message": f"q{i}"}
        ).status_code
        for i in range(4)
    ]
    assert 429 in statuses


def test_rate_limit_sets_retry_after(client, alice, monkeypatch):
    from app.api.deps import chat_limiter

    monkeypatch.setattr(chat_limiter, "capacity", 1)
    chat_limiter.reset()

    client.post("/api/chat/stream", headers=auth_header(alice), json={"message": "one"})
    blocked = client.post("/api/chat/stream", headers=auth_header(alice), json={"message": "two"})
    if blocked.status_code == 429:
        assert int(blocked.headers["Retry-After"]) >= 1


def test_quota_blocks_when_exhausted(client, alice, monkeypatch):
    monkeypatch.setattr("app.api.chat.settings.daily_token_quota", 1)
    monkeypatch.setattr("app.services.quota.settings.daily_token_quota", 1)

    stream(client, alice, "burn some tokens")
    blocked = client.post(
        "/api/chat/stream", headers=auth_header(alice), json={"message": "one more"}
    )
    assert blocked.status_code == 429
    assert "quota" in blocked.json()["detail"]


def test_usage_endpoint_reports_consumption(client, alice):
    stream(client, alice, "use some tokens")
    usage = client.get("/api/traces/usage", headers=auth_header(alice)).json()
    assert usage["tokens_used_24h"] > 0
    assert usage["daily_token_quota"] > 0


def test_rate_limiter_refills_over_time():
    from app.core.ratelimit import InMemoryRateLimiter

    limiter = InMemoryRateLimiter(capacity=2, window_seconds=0.2)
    assert limiter.allow("k")[0]
    assert limiter.allow("k")[0]
    allowed, retry_after = limiter.allow("k")
    assert not allowed and retry_after > 0

    import time

    time.sleep(0.25)
    assert limiter.allow("k")[0]


def test_rate_limiter_isolates_keys():
    from app.core.ratelimit import InMemoryRateLimiter

    limiter = InMemoryRateLimiter(capacity=1, window_seconds=60)
    assert limiter.allow("alice")[0]
    assert not limiter.allow("alice")[0]
    assert limiter.allow("bob")[0]


def test_concurrency_limiter_caps_and_releases():
    from app.core.ratelimit import ConcurrencyLimiter

    limiter = ConcurrencyLimiter(limit=2)
    assert limiter.acquire("u") and limiter.acquire("u")
    assert not limiter.acquire("u")
    limiter.release("u")
    assert limiter.acquire("u")


# ── graph routing ───────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "passages,score,expected",
    [
        ([], 0.0, GRADE_EMPTY),
        ([{"n": 1}], 0.01, GRADE_WEAK),
        ([{"n": 1}], 0.9, GRADE_GOOD),
    ],
)
def test_grade_classifies_retrieval(passages, score, expected):
    state = node_grade({"passages": passages, "retrieval_score": score})
    assert state["retrieval_grade"] == expected


def test_weak_retrieval_routes_to_corrective_web(monkeypatch):
    monkeypatch.setattr("app.graph.nodes.settings.enable_corrective_web", True)
    assert route_after_grade({"retrieval_grade": GRADE_WEAK}) == "web"
    assert route_after_grade({"retrieval_grade": GRADE_EMPTY}) == "web"


def test_good_retrieval_skips_web(monkeypatch):
    monkeypatch.setattr("app.graph.nodes.settings.enable_corrective_web", True)
    assert route_after_grade({"retrieval_grade": GRADE_GOOD}) == "augment"


def test_user_requested_web_always_routes_to_web(monkeypatch):
    monkeypatch.setattr("app.graph.nodes.settings.enable_corrective_web", False)
    assert route_after_grade({"retrieval_grade": GRADE_GOOD, "web_search_enabled": True}) == "web"


def test_corrective_web_can_be_disabled(monkeypatch):
    monkeypatch.setattr("app.graph.nodes.settings.enable_corrective_web", False)
    assert route_after_grade({"retrieval_grade": GRADE_EMPTY}) == "augment"


def test_augment_includes_all_sections_and_notes():
    state = node_augment(
        {
            "query": "what is pgvector?",
            "passages": [{"n": 1, "content": "pgvector stores embeddings", "filename": "db.md", "page": 3}],
            "memories": ["the user prefers concise answers"],
            "web_results": [{"title": "T", "url": "u", "snippet": "s"}],
            "retrieval_grade": GRADE_WEAK,
            "web_reason": "corrective",
            "rewritten": True,
            "search_query": "pgvector vector index postgres",
        }
    )
    prompt = state["augmented"]
    assert "[1] (db.md, p.3) pgvector stores embeddings" in prompt
    assert "[W1] T" in prompt
    assert "the user prefers concise answers" in prompt
    assert "pgvector vector index postgres" in prompt
    assert "Local documents did not contain a strong match" in prompt


def test_augment_warns_when_nothing_was_found():
    state = node_augment({"query": "obscure question", "passages": [], "web_results": [], "retrieval_grade": GRADE_EMPTY})
    assert "No supporting context was found" in state["augmented"]


def test_graph_compiles_with_expected_nodes(db_session):
    from app.graph.agent import compile_graph

    graph = compile_graph(db_session)
    nodes = set(graph.get_graph().nodes)
    assert {"memory", "rewrite", "retrieve", "grade", "web", "augment"} <= nodes
