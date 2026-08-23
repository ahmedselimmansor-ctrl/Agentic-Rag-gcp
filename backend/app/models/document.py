from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.config import settings
from app.db.session import Base
from app.db.types import JSONColumn, VectorColumn

STATUS_PENDING = "pending"
STATUS_PROCESSING = "processing"
STATUS_READY = "ready"
STATUS_FAILED = "failed"


class Document(Base):
    __tablename__ = "documents"
    __table_args__ = (Index("ix_documents_user_created", "user_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # Owner is authoritative for access control. conversation_id is only scoping:
    # it may be NULL (a document shared across all of that user's chats) and it is
    # nulled rather than cascaded when a chat is deleted.
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    conversation_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True, index=True
    )
    filename: Mapped[str] = mapped_column(String(512))
    mime_type: Mapped[str] = mapped_column(String(128), default="application/octet-stream")
    storage_path: Mapped[str] = mapped_column(String(1024))
    size_bytes: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # sha256 of the bytes; lets a re-upload be recognised instead of re-embedded.
    content_hash: Mapped[str] = mapped_column(String(64), default="", server_default="")
    status: Mapped[str] = mapped_column(String(32), default=STATUS_PENDING)
    error: Mapped[str] = mapped_column(Text, default="", server_default="")
    chunk_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    user = relationship("User", back_populates="documents")
    conversation = relationship("Conversation", back_populates="documents")
    chunks = relationship("Chunk", back_populates="document", cascade="all, delete-orphan")


class Chunk(Base):
    __tablename__ = "chunks"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    document_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("documents.id", ondelete="CASCADE"), index=True
    )
    content: Mapped[str] = mapped_column(Text)
    chunk_index: Mapped[int] = mapped_column(Integer, default=0)
    token_count: Mapped[int] = mapped_column(Integer, default=0)
    meta: Mapped[dict | None] = mapped_column("metadata", JSONColumn, default=None)
    embedding = mapped_column(VectorColumn(settings.embedding_dim), nullable=True)
    # Provenance for the vector. Without this a row embedded by a different model
    # (or by the offline fallback) is indistinguishable from a real one, and the
    # whole index silently becomes untrustworthy.
    embedding_model: Mapped[str] = mapped_column(String(128), default="", server_default="")
    embedding_dim: Mapped[int] = mapped_column(Integer, default=0, server_default="0")

    document = relationship("Document", back_populates="chunks")
