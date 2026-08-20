from datetime import datetime

from pydantic import BaseModel, Field


class ChatRequest(BaseModel):
    conversation_id: str | None = None
    message: str
    web_search: bool = False
    document_ids: list[str] = Field(default_factory=list)
    image_path: str | None = None


class RenameRequest(BaseModel):
    title: str


class SearchRequest(BaseModel):
    query: str
    conversation_id: str | None = None
    top_k: int = 8


class SourceOut(BaseModel):
    chunk_id: str | None = None
    document_id: str | None = None
    filename: str | None = None
    content: str
    score: float | None = None
    kind: str = "passage"


class MessageOut(BaseModel):
    id: str
    conversation_id: str
    role: str
    content: str
    sources: dict | list | None = None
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
    filename: str
    mime_type: str
    status: str
    created_at: datetime

    model_config = {"from_attributes": True}


class MemoryOut(BaseModel):
    id: str
    kind: str
    content: str
    importance: float
    created_at: datetime

    model_config = {"from_attributes": True}
