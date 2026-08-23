"""Password hashing and JWT, implemented on the standard library only.

Two deliberate choices:

* **scrypt** (RFC 7914, `hashlib.scrypt`) for passwords. It is memory-hard, ships
  with CPython, and needs no compiled extension. Parameters are stored inside the
  hash string so cost can be raised later without invalidating existing users.
* **HS256 JWT** hand-rolled over `hmac`/`hashlib`. It is ~80 lines, every claim is
  validated explicitly, and it removes a dependency from the attack surface of the
  one component that guards every route.

Both compare with `hmac.compare_digest` to avoid timing side channels.
"""

import base64
import hashlib
import hmac
import json
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

from app.config import settings

ISSUER = "luna-rag"
AUDIENCE = "luna-api"

TOKEN_TYPE_ACCESS = "access"
TOKEN_TYPE_REFRESH = "refresh"

# Rejects a password that cannot fit in scrypt's internal buffers and stops a
# multi-megabyte password from becoming a CPU exhaustion vector.
MIN_PASSWORD_LENGTH = 12
MAX_PASSWORD_LENGTH = 1024


class TokenError(Exception):
    """Raised for any malformed, tampered, expired or wrong-typed token."""


class PasswordPolicyError(ValueError):
    """Raised when a password fails the strength policy."""


# ── base64url ───────────────────────────────────────────────────────────────


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64d(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)


# ── passwords ───────────────────────────────────────────────────────────────


def validate_password_policy(password: str) -> None:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise PasswordPolicyError(
            f"password must be at least {MIN_PASSWORD_LENGTH} characters"
        )
    if len(password) > MAX_PASSWORD_LENGTH:
        raise PasswordPolicyError(
            f"password must be at most {MAX_PASSWORD_LENGTH} characters"
        )
    classes = (
        any(c.islower() for c in password),
        any(c.isupper() for c in password),
        any(c.isdigit() for c in password),
        any(not c.isalnum() for c in password),
    )
    if sum(classes) < 3:
        raise PasswordPolicyError(
            "password must mix at least three of: lowercase, uppercase, digits, symbols"
        )


def hash_password(password: str) -> str:
    """Return ``scrypt$n$r$p$salt$hash``. Cost parameters travel with the hash."""
    validate_password_policy(password)
    salt = secrets.token_bytes(16)
    n, r, p = settings.scrypt_n, settings.scrypt_r, settings.scrypt_p
    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=n,
        r=r,
        p=p,
        maxmem=n * r * 256 * 2,
        dklen=32,
    )
    return f"scrypt${n}${r}${p}${_b64e(salt)}${_b64e(derived)}"


def verify_password(password: str, stored: str) -> bool:
    """Constant-time verify. Returns False for any malformed stored hash."""
    if not stored or not password or len(password) > MAX_PASSWORD_LENGTH:
        return False
    try:
        scheme, n_s, r_s, p_s, salt_s, hash_s = stored.split("$")
        if scheme != "scrypt":
            return False
        n, r, p = int(n_s), int(r_s), int(p_s)
        salt, expected = _b64d(salt_s), _b64d(hash_s)
        derived = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=n,
            r=r,
            p=p,
            maxmem=n * r * 256 * 2,
            dklen=len(expected),
        )
    except (ValueError, TypeError, MemoryError):
        return False
    return hmac.compare_digest(derived, expected)


def needs_rehash(stored: str) -> bool:
    """True when a stored hash was made with weaker parameters than current config."""
    try:
        scheme, n_s, r_s, p_s, _, _ = stored.split("$")
    except ValueError:
        return True
    if scheme != "scrypt":
        return True
    return (int(n_s), int(r_s), int(p_s)) != (
        settings.scrypt_n,
        settings.scrypt_r,
        settings.scrypt_p,
    )


# ── JWT (HS256) ─────────────────────────────────────────────────────────────


def _sign(signing_input: bytes) -> bytes:
    return hmac.new(settings.secret_key.encode("utf-8"), signing_input, hashlib.sha256).digest()


def encode_token(
    subject: str,
    token_type: str,
    ttl: timedelta,
    token_version: int = 0,
    extra: dict[str, Any] | None = None,
) -> str:
    now = datetime.now(UTC)
    header = {"alg": "HS256", "typ": "JWT"}
    payload: dict[str, Any] = {
        "sub": subject,
        "iss": ISSUER,
        "aud": AUDIENCE,
        "typ": token_type,
        "ver": token_version,
        "iat": int(now.timestamp()),
        "nbf": int(now.timestamp()),
        "exp": int((now + ttl).timestamp()),
        "jti": secrets.token_urlsafe(16),
    }
    if extra:
        payload.update(extra)
    segments = [
        _b64e(json.dumps(header, separators=(",", ":"), sort_keys=True).encode()),
        _b64e(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()),
    ]
    signing_input = ".".join(segments).encode("ascii")
    segments.append(_b64e(_sign(signing_input)))
    return ".".join(segments)


def decode_token(token: str, expected_type: str, leeway_seconds: int = 30) -> dict[str, Any]:
    """Verify signature and every claim. Raises TokenError on any failure."""
    if not token or token.count(".") != 2:
        raise TokenError("malformed token")
    header_s, payload_s, signature_s = token.split(".")

    try:
        expected_sig = _sign(f"{header_s}.{payload_s}".encode("ascii"))
        actual_sig = _b64d(signature_s)
    except (ValueError, TypeError) as exc:
        raise TokenError("malformed signature") from exc
    # Checked before parsing the payload so unsigned input is never interpreted.
    if not hmac.compare_digest(expected_sig, actual_sig):
        raise TokenError("bad signature")

    try:
        header = json.loads(_b64d(header_s))
        payload = json.loads(_b64d(payload_s))
    except (ValueError, TypeError) as exc:
        raise TokenError("malformed payload") from exc
    if not isinstance(payload, dict) or not isinstance(header, dict):
        raise TokenError("malformed payload")

    # Pin the algorithm: never trust the header's own claim about itself.
    if header.get("alg") != "HS256":
        raise TokenError("unsupported algorithm")
    if payload.get("iss") != ISSUER or payload.get("aud") != AUDIENCE:
        raise TokenError("wrong issuer or audience")
    if payload.get("typ") != expected_type:
        raise TokenError(f"expected a {expected_type} token")
    if not payload.get("sub"):
        raise TokenError("missing subject")

    now = int(datetime.now(UTC).timestamp())
    try:
        exp = int(payload["exp"])
        nbf = int(payload.get("nbf", 0))
    except (KeyError, TypeError, ValueError) as exc:
        raise TokenError("missing or invalid expiry") from exc
    if now > exp + leeway_seconds:
        raise TokenError("token expired")
    if now + leeway_seconds < nbf:
        raise TokenError("token not yet valid")
    return payload


def create_access_token(user_id: str, token_version: int, role: str) -> str:
    return encode_token(
        user_id,
        TOKEN_TYPE_ACCESS,
        timedelta(minutes=settings.access_token_ttl_minutes),
        token_version,
        {"role": role},
    )


def create_refresh_token(user_id: str, token_version: int) -> str:
    return encode_token(
        user_id,
        TOKEN_TYPE_REFRESH,
        timedelta(days=settings.refresh_token_ttl_days),
        token_version,
    )
