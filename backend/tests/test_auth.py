import time

import pytest

from app.core.security import (
    TOKEN_TYPE_ACCESS,
    TOKEN_TYPE_REFRESH,
    PasswordPolicyError,
    TokenError,
    create_access_token,
    decode_token,
    encode_token,
    hash_password,
    needs_rehash,
    verify_password,
)
from tests.conftest import auth_header, register


# ── password hashing ────────────────────────────────────────────────────────


def test_password_round_trip():
    stored = hash_password("Str0ng!Passw0rd")
    assert stored.startswith("scrypt$")
    assert verify_password("Str0ng!Passw0rd", stored)
    assert not verify_password("wrong-password", stored)


def test_hash_is_salted():
    assert hash_password("Str0ng!Passw0rd") != hash_password("Str0ng!Passw0rd")


@pytest.mark.parametrize(
    "password",
    ["short1!A", "alllowercase123", "NOSYMBOLS12345", "a" * 2000],
)
def test_weak_passwords_rejected(password):
    with pytest.raises(PasswordPolicyError):
        hash_password(password)


@pytest.mark.parametrize(
    "stored", ["", "garbage", "scrypt$notanint$8$1$aaaa$bbbb", "bcrypt$1$2$3$4$5"]
)
def test_malformed_hash_never_verifies(stored):
    assert verify_password("anything", stored) is False


def test_needs_rehash_detects_scheme_change():
    assert needs_rehash("bcrypt$1$2$3$4$5") is True
    assert needs_rehash(hash_password("Str0ng!Passw0rd")) is False


# ── JWT ─────────────────────────────────────────────────────────────────────


def test_token_round_trip():
    token = create_access_token("user-1", token_version=3, role="admin")
    payload = decode_token(token, TOKEN_TYPE_ACCESS)
    assert payload["sub"] == "user-1"
    assert payload["ver"] == 3
    assert payload["role"] == "admin"


def test_tampered_payload_rejected():
    token = create_access_token("user-1", 0, "user")
    header, payload, signature = token.split(".")
    forged = create_access_token("attacker", 0, "admin").split(".")[1]
    with pytest.raises(TokenError, match="bad signature"):
        decode_token(f"{header}.{forged}.{signature}", TOKEN_TYPE_ACCESS)


def test_access_token_rejected_where_refresh_expected():
    token = create_access_token("user-1", 0, "user")
    with pytest.raises(TokenError, match="refresh"):
        decode_token(token, TOKEN_TYPE_REFRESH)


def test_expired_token_rejected():
    from datetime import timedelta

    token = encode_token("user-1", TOKEN_TYPE_ACCESS, timedelta(seconds=-120))
    with pytest.raises(TokenError, match="expired"):
        decode_token(token, TOKEN_TYPE_ACCESS)


@pytest.mark.parametrize("token", ["", "a.b", "a.b.c.d", "not-a-token", "..", "a.b.!!!"])
def test_malformed_tokens_rejected(token):
    with pytest.raises(TokenError):
        decode_token(token, TOKEN_TYPE_ACCESS)


def test_alg_none_attack_rejected():
    """A token claiming alg=none must not be accepted even if well-formed."""
    import base64
    import json

    def b64(raw: bytes) -> str:
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()

    header = b64(json.dumps({"alg": "none", "typ": "JWT"}).encode())
    payload = b64(json.dumps({"sub": "attacker", "typ": TOKEN_TYPE_ACCESS}).encode())
    with pytest.raises(TokenError):
        decode_token(f"{header}.{payload}.", TOKEN_TYPE_ACCESS)


# ── endpoints ───────────────────────────────────────────────────────────────


def test_register_and_me(client):
    tokens = register(client, "new@example.com")
    response = client.get("/api/auth/me", headers=auth_header(tokens))
    assert response.status_code == 200
    assert response.json()["email"] == "new@example.com"


def test_first_user_becomes_admin(client, alice, bob):
    assert client.get("/api/auth/me", headers=auth_header(alice)).json()["role"] == "admin"
    assert client.get("/api/auth/me", headers=auth_header(bob)).json()["role"] == "user"


def test_duplicate_registration_is_vague(client, alice):
    response = client.post(
        "/api/auth/register",
        json={"email": "alice@example.com", "password": "An0ther!Passw0rd"},
    )
    assert response.status_code == 400
    # Must not confirm that the address is already registered.
    assert "already" not in response.json()["detail"].lower()


def test_email_is_case_insensitive(client, alice):
    response = client.post(
        "/api/auth/login",
        json={"email": "ALICE@Example.COM", "password": "Str0ng!Passw0rd"},
    )
    assert response.status_code == 200


def test_login_wrong_password(client, alice):
    response = client.post(
        "/api/auth/login", json={"email": "alice@example.com", "password": "nope-nope-nope"}
    )
    assert response.status_code == 401


def test_refresh_issues_new_access_token(client, alice):
    response = client.post("/api/auth/refresh", json={"refresh_token": alice["refresh_token"]})
    assert response.status_code == 200
    assert response.json()["access_token"]


def test_refresh_rejects_access_token(client, alice):
    response = client.post("/api/auth/refresh", json={"refresh_token": alice["access_token"]})
    assert response.status_code == 401


def test_logout_all_revokes_existing_tokens(client, alice):
    assert client.post("/api/auth/logout-all", headers=auth_header(alice)).status_code == 204
    # The old access token carries the previous token_version.
    response = client.get("/api/auth/me", headers=auth_header(alice))
    assert response.status_code == 401
    assert "revoked" in response.json()["detail"]


def test_change_password_revokes_and_rotates(client, alice):
    response = client.post(
        "/api/auth/change-password",
        headers=auth_header(alice),
        json={"current_password": "Str0ng!Passw0rd", "new_password": "Rotated!Passw0rd1"},
    )
    assert response.status_code == 204
    assert client.get("/api/auth/me", headers=auth_header(alice)).status_code == 401
    assert (
        client.post(
            "/api/auth/login",
            json={"email": "alice@example.com", "password": "Rotated!Passw0rd1"},
        ).status_code
        == 200
    )


@pytest.mark.parametrize(
    "path,method",
    [
        ("/api/chats", "get"),
        ("/api/documents", "get"),
        ("/api/traces", "get"),
        ("/api/auth/me", "get"),
    ],
)
def test_endpoints_require_authentication(client, path, method):
    assert getattr(client, method)(path).status_code == 401


def test_unknown_email_login_is_not_faster(client, alice):
    """Timing must not reveal whether an address is registered."""
    def timed(email: str) -> float:
        start = time.perf_counter()
        client.post("/api/auth/login", json={"email": email, "password": "Wr0ng!Passw0rd"})
        return time.perf_counter() - start

    unknown = min(timed("nobody@example.com") for _ in range(3))
    known = min(timed("alice@example.com") for _ in range(3))
    # Both paths are padded to the same floor, so neither should dominate.
    assert abs(unknown - known) < 0.15
