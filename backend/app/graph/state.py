from typing import TypedDict


class AgentState(TypedDict, total=False):
    conversation_id: str
    query: str
    web_search_enabled: bool
    document_ids: list[str]
    image_path: str | None
    history: list[dict]
    summary: str
    memories: list[str]
    retrieved: list[dict]
    passages: list[dict]
    web_results: list[dict]
    augmented: str
    answer: str
    tokens: list[str]
    tools_used: list[str]
    retrieve_error: str
    ready_to_generate: bool
