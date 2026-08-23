"""Shared FastAPI dependencies: authentication, authorisation, rate limits.

Every data-bearing route depends on `CurrentUser`. Ownership helpers here are the
single place tenancy is enforced, so a new route cannot accidentally skip it.
"""

from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.config import settings
from app.core.logging import get_logger, user_id_var
from app.core.ratelimit import ConcurrencyLimiter, InMemoryRateLimiter
from app.core.security import TOKEN_TYPE_ACCESS, TokenError, decode_token
from app.db.session import get_db
from app.models.conversation import Conversation
from app.models.document import Document
from app.models.user import User

log = get_logger(__name__)

# auto_error=False so a missing header produces our own 401 with a WWW-Authenticate
# challenge rather than FastAPI's bare 403.
_bearer = HTTPBearer(auto_error=False)

chat_limiter = InMemoryRateLimiter(settings.rate_limit_chat_per_minute, 60.0)
search_limiter = InMemoryRateLimiter(settings.rate_limit_search_per_minute, 60.0)
upload_limiter = InMemoryRateLimiter(settings.rate_limit_upload_per_hour, 3600.0)
auth_limiter = InMemoryRateLimiter(settings.rate_limit_auth_per_minute, 60.0)
stream_limiter = ConcurrencyLimiter(settings.max_concurrent_streams_per_user)


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status.HTTP_401_UNAUTHORIZED,
        detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def get_current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    db: Annotated[Session, Depends(get_db)],
) -> User:
    if credentials is None or not credentials.credentials:
        raise _unauthorized("not authenticated")
    try:
        payload = decode_token(credentials.credentials, TOKEN_TYPE_ACCESS)
    except TokenError as exc:
        raise _unauthorized(str(exc)) from exc

    user = db.get(User, payload["sub"])
    if user is None or not user.is_active:
        raise _unauthorized("account not found or disabled")
    # A token minted before a password change or forced sign-out carries a stale
    # version and must stop working immediately.
    if int(payload.get("ver", -1)) != user.token_version:
        raise _unauthorized("session has been revoked")

    user_id_var.set(user.id)
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]
DbSession = Annotated[Session, Depends(get_db)]


def require_admin(user: CurrentUser) -> User:
    if not user.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "administrator access required")
    return user


AdminUser = Annotated[User, Depends(require_admin)]


# ── ownership ───────────────────────────────────────────────────────────────


def owned_conversation(db: Session, conversation_id: str, user: User) -> Conversation:
    """Fetch a conversation the user owns, or 404.

    Returns 404 (not 403) for someone else's id so the endpoint cannot be used to
    probe which conversation ids exist.
    """
    conv = db.get(Conversation, conversation_id)
    if conv is None or conv.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "chat not found")
    return conv


def owned_document(db: Session, document_id: str, user: User) -> Document:
    doc = db.get(Document, document_id)
    if doc is None or doc.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "document not found")
    return doc


def owned_document_ids(db: Session, document_ids: list[str], user: User) -> list[str]:
    """Filter a client-supplied id list down to the ones this user actually owns.

    Retrieval scoping depends on this: an unfiltered list would let a caller read
    chunks out of another tenant's documents.
    """
    if not document_ids:
        return []
    rows = (
        db.query(Document.id)
        .filter(Document.id.in_(document_ids[:50]), Document.user_id == user.id)
        .all()
    )
    return [r[0] for r in rows]


# ── rate limiting ───────────────────────────────────────────────────────────


def _enforce(limiter: InMemoryRateLimiter, key: str, what: str) -> None:
    allowed, retry_after = limiter.allow(key)
    if not allowed:
        log.warning("rate limit hit", extra={"limit": what, "retry_after": round(retry_after, 2)})
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            f"rate limit exceeded for {what}; retry in {retry_after:.0f}s",
            headers={"Retry-After": str(max(1, int(retry_after + 0.5)))},
        )


def rate_limit_chat(user: CurrentUser) -> User:
    _enforce(chat_limiter, user.id, "chat")
    return user


def rate_limit_search(user: CurrentUser) -> User:
    _enforce(search_limiter, user.id, "search")
    return user


def rate_limit_upload(user: CurrentUser) -> User:
    _enforce(upload_limiter, user.id, "upload")
    return user


# Authenticated *and* rate limited. Routes annotate with these instead of
# combining CurrentUser with a second Depends, which FastAPI rejects.
ChatUser = Annotated[User, Depends(rate_limit_chat)]
SearchUser = Annotated[User, Depends(rate_limit_search)]
UploadUser = Annotated[User, Depends(rate_limit_upload)]


def rate_limit_auth(request: Request) -> None:
    """Keyed by client IP because there is no authenticated user yet."""
    client = request.client.host if request.client else "unknown"
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        # Cloud Run appends the real client IP; the left-most entry is the caller.
        client = forwarded.split(",")[0].strip() or client
    _enforce(auth_limiter, client, "authentication")


def reset_all_limiters() -> None:
    """Test helper — keeps limiter state from leaking between test cases."""
    for limiter in (chat_limiter, search_limiter, upload_limiter, auth_limiter):
        limiter.reset()
    stream_limiter.reset()
