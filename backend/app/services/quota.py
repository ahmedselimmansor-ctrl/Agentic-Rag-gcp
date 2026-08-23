"""Per-user daily token quota.

Unlike the in-process rate limiter, this is enforced against Postgres, so the
ceiling holds across every Cloud Run instance. It is the actual spend control:
rate limiting shapes burst traffic, this caps the bill.

Counted from `traces`, which already records real `tokens_in`/`tokens_out` per
turn, so there is no second source of truth to keep in sync.
"""

from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import settings
from app.core.logging import get_logger
from app.models.trace import Trace

log = get_logger(__name__)


class QuotaExceeded(Exception):
    def __init__(self, used: int, limit: int) -> None:
        self.used = used
        self.limit = limit
        super().__init__(f"daily token quota exhausted ({used}/{limit})")


def tokens_used_today(db: Session, user_id: str) -> int:
    since = datetime.now(UTC) - timedelta(days=1)
    total = db.execute(
        select(func.coalesce(func.sum(Trace.tokens_in + Trace.tokens_out), 0))
        .where(Trace.user_id == user_id)
        .where(Trace.created_at >= since)
    ).scalar_one()
    return int(total or 0)


def check_quota(db: Session, user_id: str) -> int:
    """Raise QuotaExceeded if the user is over budget. Returns tokens used."""
    if settings.daily_token_quota <= 0:
        return 0
    used = tokens_used_today(db, user_id)
    if used >= settings.daily_token_quota:
        log.warning("quota exceeded", extra={"used": used, "limit": settings.daily_token_quota})
        raise QuotaExceeded(used, settings.daily_token_quota)
    return used


def quota_status(db: Session, user_id: str) -> dict:
    used = tokens_used_today(db, user_id)
    limit = settings.daily_token_quota
    return {
        "tokens_used_24h": used,
        "daily_token_quota": limit,
        "remaining": max(0, limit - used) if limit > 0 else None,
    }
