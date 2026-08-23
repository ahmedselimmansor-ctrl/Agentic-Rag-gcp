from datetime import datetime

from pydantic import BaseModel, Field, field_validator

from app.config import settings


class ChatRequest(BaseModel):
    conversation_id: str | None = Field(default=None, max_length=36)
    message: str = Field(min_length=1)
    web_search: bool = False
    document_ids: list[str] = Field(default_factory=list, max_length=50)
    # `image_path` is deliberately absent. It used to be client-supplied and was
    # read straight off disk, which was an arbitrary file read. The image is now
    # derived server-side from a document row the caller owns.

    @field_validator("message")
    @classmethod
    def _bounded_message(cls, v: str) -> str:
        stripped = v.strip()
        if not stripped:
            raise ValueError("message cannot be empty")
        if len(stripped) > settings.max_message_chars:
            raise ValueError(f"message exceeds {settings.max_message_chars} characters")
        return stripped


class RenameRequest(BaseModel):
    title: str = Field(min_length=1, max_length=255)

    @field_validator("title")
    @classmethod
    def _clean_title(cls, v: str) -> str:
        title = " ".join(v.split())
        if not title:
            raise ValueError("title cannot be empty")
        return title[:255]


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    conversation_id: str | None = Field(default=None, max_length=36)
    document_ids: list[str] = Field(default_factory=list, max_length=50)
    top_k: int = Field(default=8, ge=1, le=50)


class SourceOut(BaseModel):
    n: int
    chunk_id: str | None = None
    document_id: str | None = None
    filename: str | None = None
    page: int | None = None
    content: str
    score: float | None = None
    kind: str = "passage"


class MessageOut(BaseModel):
    id: str
    conversation_id: str
    role: str
    content: str
    sources: dict | list | None = None
    tokens_in: int = 0
    tokens_out: int = 0
    created_at: datetime

    model_config = {"from_attributes": True}


class ConversationOut(BaseModel):
    id: str
    title: str
    updated_at: datetime
    created_at: datetime

    model_config = {"from_attributes": True}


class DocumentOut(BaseModel):
    id: str
    conversation_id: str | None = None
    filename: str
    mime_type: str
    status: str
    error: str = ""
    size_bytes: int = 0
    chunk_count: int = 0
    created_at: datetime

    model_config = {"from_attributes": True}


class MemoryOut(BaseModel):
    id: str
    kind: str
    content: str
    importance: float
    created_at: datetime

    model_config = {"from_attributes": True}


class TraceOut(BaseModel):
    id: str
    conversation_id: str | None = None
    query: str
    rewritten_query: str = ""
    answer: str
    latency_ms: int
    retrieval_ms: int = 0
    generation_ms: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    score: float | None = None
    degraded: bool = False
    error: str = ""
    created_at: datetime

    model_config = {"from_attributes": True}
