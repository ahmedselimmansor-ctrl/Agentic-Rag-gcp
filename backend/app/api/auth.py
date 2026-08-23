import time

from fastapi import APIRouter, Depends, HTTPException, status

from app.api.deps import CurrentUser, DbSession, rate_limit_auth
from app.config import settings
from app.core.logging import get_logger
from app.core.security import TOKEN_TYPE_REFRESH, TokenError, decode_token
from app.models.user import User
from app.schemas.auth import (
    ChangePasswordRequest,
    LoginRequest,
    RefreshRequest,
    RegisterRequest,
    TokenResponse,
    UserOut,
)
from app.services.auth import (
    AuthError,
    RegistrationError,
    authenticate,
    change_password,
    issue_tokens,
    register_user,
    revoke_all_sessions,
    wait_for_constant_time,
)

log = get_logger(__name__)

router = APIRouter(prefix="/api/auth", tags=["auth"], dependencies=[Depends(rate_limit_auth)])


@router.post("/register", response_model=TokenResponse, status_code=status.HTTP_201_CREATED)
def register(body: RegisterRequest, db: DbSession) -> TokenResponse:
    if not settings.allow_registration:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "registration is closed")
    try:
        user = register_user(db, body.email, body.password, body.display_name)
    except RegistrationError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    return TokenResponse(**issue_tokens(user))


@router.post("/login", response_model=TokenResponse)
def login(body: LoginRequest, db: DbSession) -> TokenResponse:
    started = time.monotonic()
    try:
        user = authenticate(db, body.email, body.password)
    except AuthError as exc:
        wait_for_constant_time(started)
        log.info("login failed")
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(exc)) from exc
    return TokenResponse(**issue_tokens(user))


@router.post("/refresh", response_model=TokenResponse)
def refresh(body: RefreshRequest, db: DbSession) -> TokenResponse:
    try:
        payload = decode_token(body.refresh_token, TOKEN_TYPE_REFRESH)
    except TokenError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(exc)) from exc

    user = db.get(User, payload["sub"])
    if user is None or not user.is_active:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "account not found or disabled")
    if int(payload.get("ver", -1)) != user.token_version:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "session has been revoked")
    return TokenResponse(**issue_tokens(user))


@router.get("/me", response_model=UserOut)
def me(user: CurrentUser) -> User:
    return user


@router.post("/change-password", status_code=status.HTTP_204_NO_CONTENT)
def post_change_password(body: ChangePasswordRequest, user: CurrentUser, db: DbSession) -> None:
    try:
        change_password(db, user, body.current_password, body.new_password)
    except AuthError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc


@router.post("/logout-all", status_code=status.HTTP_204_NO_CONTENT)
def logout_all(user: CurrentUser, db: DbSession) -> None:
    """Invalidate every access and refresh token already issued to this user."""
    revoke_all_sessions(db, user)
