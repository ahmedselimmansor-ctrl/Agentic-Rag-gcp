"""Regression tests for the vulnerabilities this rewrite closed."""

import pytest

from app.services.storage import (
    StorageError,
    UnsafePathError,
    assert_safe_path,
    read_bytes,
    safe_name,
    validate_upload,
)
from tests.conftest import auth_header

PNG_HEADER = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
PDF_HEADER = b"%PDF-1.7\n" + b"\x00" * 64


# ── arbitrary file read via image_path ──────────────────────────────────────


@pytest.mark.parametrize(
    "path",
    [
        "/etc/passwd",
        "/etc/shadow",
        "../../etc/passwd",
        "../../../root/.ssh/id_rsa",
        "/proc/self/environ",
        "~/.aws/credentials",
    ],
)
def test_reads_outside_upload_root_are_blocked(path, tmp_path, monkeypatch):
    monkeypatch.setattr("app.services.storage.settings.upload_dir", str(tmp_path))
    with pytest.raises(UnsafePathError):
        assert_safe_path(path)
    with pytest.raises(UnsafePathError):
        read_bytes(path)


def test_symlink_out_of_root_is_blocked(tmp_path, monkeypatch):
    """`..` filtering alone is not enough — resolve() must defeat symlinks too."""
    root = tmp_path / "uploads"
    root.mkdir()
    secret = tmp_path / "secret.txt"
    secret.write_text("classified")
    link = root / "innocent.txt"
    link.symlink_to(secret)

    monkeypatch.setattr("app.services.storage.settings.upload_dir", str(root))
    with pytest.raises(UnsafePathError):
        assert_safe_path(str(link))


def test_path_inside_root_is_allowed(tmp_path, monkeypatch):
    root = tmp_path / "uploads"
    root.mkdir()
    target = root / "ok.txt"
    target.write_text("fine")
    monkeypatch.setattr("app.services.storage.settings.upload_dir", str(root))
    assert read_bytes(str(target)) == b"fine"


@pytest.mark.parametrize("path", ["gs://someone-elses-bucket/secret", "gs://other/../x"])
def test_foreign_gcs_buckets_are_blocked(path, monkeypatch, tmp_path):
    monkeypatch.setattr("app.services.storage.settings.upload_dir", str(tmp_path))
    monkeypatch.setattr("app.services.storage.settings.gcs_bucket", "my-bucket")
    with pytest.raises(UnsafePathError):
        assert_safe_path(path)


def test_chat_request_rejects_image_path(client, alice):
    """The field is gone from the schema; sending it must not reach the filesystem."""
    response = client.post(
        "/api/chat/stream",
        headers=auth_header(alice),
        json={"message": "read this", "image_path": "/etc/passwd"},
    )
    # Extra fields are ignored, so the request succeeds but the path is never used.
    assert response.status_code == 200
    from app.schemas.chat import ChatRequest

    assert "image_path" not in ChatRequest.model_fields


# ── filename sanitisation ───────────────────────────────────────────────────


@pytest.mark.parametrize(
    "raw,expected_absent",
    [
        ("../../etc/passwd", "/"),
        ("..\\..\\windows\\system32", "\\"),
        ("a/b/c.pdf", "/"),
        ("evil\x00.pdf", "\x00"),
    ],
)
def test_safe_name_strips_traversal(raw, expected_absent):
    assert expected_absent not in safe_name(raw)


def test_safe_name_never_empty():
    assert safe_name("") == "upload.bin"
    assert safe_name("...") == "upload.bin"


def test_safe_name_is_length_bounded():
    assert len(safe_name("x" * 500 + ".pdf")) <= 180


# ── upload validation ───────────────────────────────────────────────────────


def test_rejects_executable_upload():
    with pytest.raises(StorageError, match="unsupported file type"):
        validate_upload("payload.sh", "application/x-sh", b"#!/bin/sh\nrm -rf /\n")


def test_rejects_empty_file():
    with pytest.raises(StorageError, match="empty"):
        validate_upload("a.txt", "text/plain", b"")


def test_rejects_oversized_file(monkeypatch):
    monkeypatch.setattr("app.services.storage.settings.max_upload_bytes", 10)
    with pytest.raises(StorageError, match="too large"):
        validate_upload("a.txt", "text/plain", b"12345678901")


def test_rejects_content_type_mismatch():
    """A .png extension with non-PNG bytes must not pass magic-byte checking."""
    with pytest.raises(StorageError, match="does not look like"):
        validate_upload("fake.png", "image/png", b"this is not a png")


def test_accepts_valid_png_and_pdf():
    assert validate_upload("logo.png", "image/png", PNG_HEADER)[1] == "image/png"
    assert validate_upload("doc.pdf", "application/pdf", PDF_HEADER)[1] == "application/pdf"


def test_infers_type_from_extension_when_octet_stream():
    _, mime = validate_upload("notes.md", "application/octet-stream", b"# hello")
    assert mime == "text/markdown"


def test_upload_endpoint_rejects_bad_type(client, alice):
    response = client.post(
        "/api/documents",
        headers=auth_header(alice),
        files={"file": ("payload.sh", b"#!/bin/sh", "application/x-sh")},
    )
    assert response.status_code == 400


# ── input bounds ────────────────────────────────────────────────────────────


def test_oversized_message_rejected(client, alice):
    from app.config import settings

    response = client.post(
        "/api/chat/stream",
        headers=auth_header(alice),
        json={"message": "x" * (settings.max_message_chars + 1)},
    )
    assert response.status_code == 422


def test_blank_message_rejected(client, alice):
    response = client.post(
        "/api/chat/stream", headers=auth_header(alice), json={"message": "   "}
    )
    assert response.status_code == 422


def test_cors_wildcard_is_rejected_by_config():
    from pydantic import ValidationError

    from app.config import Settings

    with pytest.raises(ValidationError, match="explicit origins"):
        Settings(_env_file=None, cors_origins="*")


def test_production_rejects_default_secret():
    from pydantic import ValidationError

    from app.config import Settings

    with pytest.raises(ValidationError, match="SECRET_KEY"):
        Settings(
            _env_file=None,
            app_env="production",
            secret_key="change-me",
            cors_origins="https://app.example.com",
        )


def test_production_rejects_http_origin():
    from pydantic import ValidationError

    from app.config import Settings

    with pytest.raises(ValidationError, match="https"):
        Settings(
            _env_file=None,
            app_env="production",
            secret_key="a" * 40,
            cors_origins="http://insecure.example.com",
        )


def test_embedding_dim_mismatch_rejected():
    from pydantic import ValidationError

    from app.config import Settings

    with pytest.raises(ValidationError, match="768-d vectors"):
        Settings(_env_file=None, embedding_model="tongyi-embedding-vision-flash", embedding_dim=1024)


def test_wrong_dashscope_region_rejected():
    from pydantic import ValidationError

    from app.config import Settings

    # tongyi-embedding-vision-flash is Singapore-only; pointing at Beijing was
    # the bug that made every embedding call fail silently.
    with pytest.raises(ValidationError, match="only served from"):
        Settings(
            _env_file=None,
            embedding_model="tongyi-embedding-vision-flash",
            dashscope_region="cn",
            dashscope_base_url="",
        )


def test_security_headers_present(client):
    response = client.get("/health")
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["X-Request-ID"]


def test_error_response_hides_internals(client, alice, monkeypatch):
    """A 500 must not leak an exception message."""
    from fastapi.testclient import TestClient

    from app.main import app

    monkeypatch.setattr(
        "app.api.chats.select", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("db secret leak"))
    )
    # The default TestClient re-raises server exceptions, which would bypass the
    # handler under test; a real deployment returns the sanitised body.
    with TestClient(app, raise_server_exceptions=False) as raw:
        response = raw.get("/api/chats", headers=auth_header(alice))
    assert response.status_code == 500
    assert "db secret leak" not in response.text
    assert response.json()["detail"] == "internal server error"
