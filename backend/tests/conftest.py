"""Test fixtures.

The suite runs entirely offline against SQLite so `pytest` needs no services.
Tests that require real Postgres features (pgvector distance operators, the
`content_tsv` generated column) are marked `postgres` and skipped unless
`TEST_DATABASE_URL` is set.
"""

import os
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

# Must be set before any app module reads settings.
os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault("SECRET_KEY", "test-secret-key-that-is-long-enough-000000")
os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("OPENAI_API_KEY", "")
os.environ.setdefault("DASHSCOPE_API_KEY", "")
# Keeps password hashing fast enough that the suite is not dominated by scrypt.
os.environ.setdefault("SCRYPT_N", "1024")
# The suite must not touch the network. Corrective RAG would otherwise fire a
# real DuckDuckGo query on every turn where retrieval comes back empty; tests
# that exercise the routing enable it explicitly via monkeypatch.
os.environ.setdefault("ENABLE_CORRECTIVE_WEB", "false")

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from app.api.deps import reset_all_limiters  # noqa: E402
from app.db.session import Base, get_db  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture
def db_engine():
    # StaticPool + a shared in-memory database so the request thread and the test
    # see the same data.
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    yield engine
    Base.metadata.drop_all(engine)
    engine.dispose()


@pytest.fixture
def db_session(db_engine) -> Iterator:
    factory = sessionmaker(bind=db_engine, autoflush=False, expire_on_commit=False)
    session = factory()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def client(db_engine, monkeypatch, tmp_path) -> Iterator[TestClient]:
    factory = sessionmaker(bind=db_engine, autoflush=False, expire_on_commit=False)

    def override_get_db():
        session = factory()
        try:
            yield session
        finally:
            session.close()

    # Background ingestion and the chat stream open their own sessions.
    monkeypatch.setattr("app.db.session.SessionLocal", factory)
    monkeypatch.setattr("app.api.chat.SessionLocal", factory)
    monkeypatch.setattr("app.services.storage.settings.upload_dir", str(tmp_path))

    app.dependency_overrides[get_db] = override_get_db
    reset_all_limiters()
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
    reset_all_limiters()


def register(client: TestClient, email: str, password: str = "Str0ng!Passw0rd") -> dict:
    response = client.post(
        "/api/auth/register",
        json={"email": email, "password": password, "display_name": email.split("@")[0]},
    )
    assert response.status_code == 201, response.text
    return response.json()


def auth_header(tokens: dict) -> dict:
    return {"Authorization": f"Bearer {tokens['access_token']}"}


@pytest.fixture
def alice(client: TestClient) -> dict:
    """First registered account, so it is the bootstrap administrator."""
    return register(client, "alice@example.com")


@pytest.fixture
def bob(client: TestClient) -> dict:
    return register(client, "bob@example.com")


@pytest.fixture
def sample_upload() -> Iterator[Path]:
    with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8") as handle:
        handle.write(
            "# pgvector\n\n"
            "pgvector stores embeddings in PostgreSQL and ranks neighbours by "
            "cosine or L2 distance.\n\n"
            "# Reranking\n\n"
            "A cross-encoder reranker scores query-passage pairs more precisely "
            "than a bi-encoder.\n"
        )
        path = Path(handle.name)
    yield path
    path.unlink(missing_ok=True)
