from fastapi import APIRouter, Query
from sqlalchemy import select

from app.api.deps import AdminUser, CurrentUser, DbSession
from app.models.trace import Trace
from app.schemas.chat import TraceOut
from app.services.quota import quota_status

router = APIRouter(prefix="/api/traces", tags=["traces"])


@router.get("", response_model=list[TraceOut])
def list_traces(
    user: CurrentUser,
    db: DbSession,
    limit: int = Query(default=50, ge=1, le=200),
    conversation_id: str | None = Query(default=None, max_length=36),
):
    """A user's own traces.

    Traces hold full prompts and answers. This endpoint previously returned every
    user's traces to anyone who asked; it is now scoped to the caller.
    """
    stmt = (
        select(Trace)
        .where(Trace.user_id == user.id)
        .order_by(Trace.created_at.desc())
        .limit(limit)
    )
    if conversation_id:
        stmt = stmt.where(Trace.conversation_id == conversation_id)
    return db.execute(stmt).scalars().all()


@router.get("/usage")
def usage(user: CurrentUser, db: DbSession):
    """Rolling 24h token usage against this user's quota."""
    return quota_status(db, user.id)


@router.get("/all", response_model=list[TraceOut])
def list_all_traces(
    admin: AdminUser,
    db: DbSession,
    limit: int = Query(default=50, ge=1, le=200),
    degraded_only: bool = Query(default=False),
):
    """Cross-tenant trace view. Administrators only."""
    stmt = select(Trace).order_by(Trace.created_at.desc()).limit(limit)
    if degraded_only:
        stmt = stmt.where(Trace.degraded.is_(True))
    return db.execute(stmt).scalars().all()
