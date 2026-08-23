from typing import TypedDict


class AgentState(TypedDict, total=False):
    # ── inputs ──────────────────────────────────────────────────────────────
    user_id: str
    conversation_id: str
    current_message_id: str
    query: str
    web_search_enabled: bool
    document_ids: list[str]
    image_path: str | None

    # ── memory ──────────────────────────────────────────────────────────────
    history: list[dict]
    summary: str
    memories: list[str]

    # ── retrieval ───────────────────────────────────────────────────────────
    search_query: str          # possibly rewritten; what retrieval actually used
    rewritten: bool
    retrieved: list[dict]
    passages: list[dict]
    retrieval_score: float     # mean rerank score of the returned passages
    retrieval_grade: str       # "good" | "weak" | "empty"
    dense_count: int
    sparse_count: int
    rerank_model: str
    embedding_model: str
    retrieve_error: str

    # ── web ─────────────────────────────────────────────────────────────────
    web_results: list[dict]
    web_reason: str            # "user" | "corrective" | ""

    # ── output ──────────────────────────────────────────────────────────────
    augmented: str
    answer: str
    tools_used: list[str]
    degraded: bool
    retrieval_ms: int
