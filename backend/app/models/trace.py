from datetime import datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base
from app.db.types import JSONColumn


class Trace(Base):
    """Per-turn debug + cost record. Contains raw prompts and answers, so it is
    admin-only to read and always scoped to the owning user."""

    __tablename__ = "traces"
    __table_args__ = (Index("ix_traces_user_created", "user_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    conversation_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    request_id: Mapped[str] = mapped_column(String(64), default="", server_default="")
    query: Mapped[str] = mapped_column(Text)
    rewritten_query: Mapped[str] = mapped_column(Text, default="", server_default="")
    retrieved: Mapped[dict | None] = mapped_column(JSONColumn, default=None)
    reranked: Mapped[dict | None] = mapped_column(JSONColumn, default=None)
    augmented_prompt: Mapped[str] = mapped_column(Text, default="")
    answer: Mapped[str] = mapped_column(Text, default="")
    tools_used: Mapped[dict | None] = mapped_column(JSONColumn, default=None)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    retrieval_ms: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    generation_ms: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    tokens_in: Mapped[int] = mapped_column(Integer, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, default=0)
    # Mean rerank score of the passages actually shown to the model. This is the
    # signal the CRAG grader uses and the number the eval harness tracks.
    score: Mapped[float | None] = mapped_column(Float, nullable=True)
    # True when the turn ran on offline/fallback providers, so eval runs can
    # exclude it instead of treating fallback output as a real quality signal.
    degraded: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    error: Mapped[str] = mapped_column(Text, default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
