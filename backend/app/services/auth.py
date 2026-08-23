import time

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.core.ids import new_id
from app.core.logging import get_logger
from app.core.security import (
    PasswordPolicyError,
    create_access_token,
    create_refresh_token,
    hash_password,
    needs_rehash,
    verify_password,
)
from app.models.user import ROLE_ADMIN, ROLE_USER, User

log = get_logger(__name__)

# A dummy hash with current parameters. Verifying against it when the email is
# unknown keeps login timing flat, so the endpoint cannot be used to enumerate
# which addresses are registered.
_DUMMY_HASH = hash_password("Nx7!dummy-Password-0")


class AuthError(Exception):
    """Authentication failed. The message is safe to return to a client."""


class RegistrationError(Exception):
    pass


def normalize_email(email: str) -> str:
    return (email or "").strip().lower()


def get_user_by_email(db: Session, email: str) -> User | None:
    return db.execute(select(User).where(User.email == normalize_email(email))).scalar_one_or_none()


def register_user(
    db: Session, email: str, password: str, display_name: str = "", role: str = ROLE_USER
) -> User:
    normalized = normalize_email(email)
    if not normalized or "@" not in normalized:
        raise RegistrationError("a valid email address is required")

    try:
        password_hash = hash_password(password)
    except PasswordPolicyError as exc:
        raise RegistrationError(str(exc)) from exc

    # First account bootstraps the admin so a fresh deployment is usable without
    # a manual database edit.
    is_first_user = db.execute(select(func.count()).select_from(User)).scalar_one() == 0
    user = User(
        id=new_id(),
        email=normalized,
        password_hash=password_hash,
        display_name=(display_name or normalized.split("@")[0])[:120],
        role=ROLE_ADMIN if is_first_user else role,
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        # Unique violation on email. Deliberately vague to avoid enumeration.
        raise RegistrationError("could not create account with those details") from exc
    db.refresh(user)
    log.info("user registered", extra={"new_user_id": user.id, "role": user.role})
    return user


def authenticate(db: Session, email: str, password: str) -> User:
    user = get_user_by_email(db, email)
    if user is None:
        # Burn equivalent CPU so the unknown-email path is not measurably faster.
        verify_password(password, _DUMMY_HASH)
        raise AuthError("invalid email or password")

    if not verify_password(password, user.password_hash):
        raise AuthError("invalid email or password")
    if not user.is_active:
        raise AuthError("account is disabled")

    # Opportunistically upgrade a hash made with older scrypt parameters.
    if needs_rehash(user.password_hash):
        try:
            user.password_hash = hash_password(password)
        except PasswordPolicyError:
            pass  # An existing password that no longer meets policy still logs in.

    user.last_login_at = func.now()
    db.commit()
    return user


def issue_tokens(user: User) -> dict:
    return {
        "access_token": create_access_token(user.id, user.token_version, user.role),
        "refresh_token": create_refresh_token(user.id, user.token_version),
        "token_type": "bearer",
        "expires_in": settings.access_token_ttl_minutes * 60,
    }


def change_password(db: Session, user: User, current_password: str, new_password: str) -> None:
    if not verify_password(current_password, user.password_hash):
        raise AuthError("current password is incorrect")
    try:
        user.password_hash = hash_password(new_password)
    except PasswordPolicyError as exc:
        raise AuthError(str(exc)) from exc
    # Invalidates every token issued before this moment.
    user.token_version += 1
    db.commit()
    log.info("password changed", extra={"changed_user_id": user.id})


def revoke_all_sessions(db: Session, user: User) -> None:
    user.token_version += 1
    db.commit()


def wait_for_constant_time(started: float, floor_seconds: float = 0.25) -> None:
    """Pad a failed auth attempt to a fixed floor to flatten timing further."""
    remaining = floor_seconds - (time.monotonic() - started)
    if remaining > 0:
        time.sleep(remaining)
