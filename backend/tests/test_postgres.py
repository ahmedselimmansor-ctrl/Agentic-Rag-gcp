"""Tests that need a real PostgreSQL with pgvector.

Skipped unless `TEST_DATABASE_URL` is set. These cover the parts SQLite cannot
model at all: the `<=>` distance operator, the HNSW index, the `content_tsv`
generated column and the GIN full-text index — in other words, every line of
raw SQL in `app.services.retrieval`, which is exactly where a silent
tenancy or correctness bug would hide.

    docker compose up postgres -d
    TEST_DATABASE_URL=postgresql+psycopg://rag:rag@localhost:5432/agentic_rag \
      pytest -m postgres
"""

import os

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.core.ids import new_id
from app.models.conversation import Conversation
from app.models.document import STATUS_READY, Chunk, Document
from app.models.user import User
from app.services.embeddings import OFFLINE_MODEL, offline_embed
from app.services.retrieval import keyword_search, retrieve_and_rerank, similarity_search

pytestmark = pytest.mark.postgres

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "")

CORPUS = [
    ("pgvector.md", "pgvector ranks neighbours by cosine distance inside PostgreSQL."),
    ("rerank.md", "A cross encoder reranker scores query passage pairs precisely."),
    ("memory.md", "Long term memory stores durable user facts as embeddings."),
]


@pytest.fixture(scope="module")
def engine():
    if not TEST_DATABASE_URL:
        pytest.skip("TEST_DATABASE_URL not set")
    engine = create_engine(TEST_DATABASE_URL, future=True)
    with engine.connect() as conn:
        # Confirms migrations ran; create_all cannot produce the generated column.
        missing = conn.execute(
            text("SELECT to_regclass('public.chunks') IS NULL")
        ).scalar_one()
        if missing:
            pytest.skip("schema not migrated — run `alembic upgrade head`")
    yield engine
    engine.dispose()


@pytest.fixture
def session(engine):
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    db = factory()
    created: list = []
    try:
        yield db, created
    finally:
        db.rollback()
        for obj in reversed(created):
            db.delete(db.merge(obj))
        db.commit()
        db.close()


def seed(db, created, email: str) -> tuple[User, Conversation]:
    user = User(id=new_id(), email=email, password_hash="!disabled", display_name="t")
    db.add(user)
    created.append(user)
    conversation = Conversation(id=new_id(), user_id=user.id, title="t")
    db.add(conversation)
    created.append(conversation)
    db.commit()

    for filename, body in CORPUS:
        document = Document(
            id=new_id(),
            user_id=user.id,
            conversation_id=conversation.id,
            filename=filename,
            mime_type="text/markdown",
            storage_path=f"/tmp/{filename}",
            status=STATUS_READY,
        )
        db.add(document)
        created.append(document)
        db.flush()
        db.add(
            Chunk(
                id=new_id(),
                document_id=document.id,
                content=body,
                chunk_index=0,
                token_count=len(body.split()),
                embedding=offline_embed(body),
                embedding_model=OFFLINE_MODEL,
                embedding_dim=len(offline_embed(body)),
            )
        )
    db.commit()
    return user, conversation


def test_pgvector_extension_is_installed(engine):
    with engine.connect() as conn:
        assert conn.execute(
            text("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
        ).scalar_one_or_none()


def test_hnsw_and_gin_indexes_exist(engine):
    """These are the difference between a millisecond query and a table scan."""
    with engine.connect() as conn:
        indexes = {
            r[0] for r in conn.execute(text("SELECT indexname FROM pg_indexes WHERE schemaname='public'"))
        }
    assert "ix_chunks_embedding_hnsw" in indexes
    assert "ix_memories_embedding_hnsw" in indexes
    assert "ix_chunks_content_tsv" in indexes
    assert "ix_messages_conversation_created" in indexes


def test_content_tsv_is_generated(engine):
    with engine.connect() as conn:
        generated = conn.execute(
            text(
                "SELECT is_generated FROM information_schema.columns "
                "WHERE table_name='chunks' AND column_name='content_tsv'"
            )
        ).scalar_one_or_none()
    assert generated == "ALWAYS"


def test_dense_search_ranks_the_right_chunk(session):
    db, created = session
    user, conversation = seed(db, created, f"dense-{new_id()}@example.com")

    hits = similarity_search(
        db,
        offline_embed("cosine distance neighbours postgres"),
        user_id=user.id,
        embedding_model=OFFLINE_MODEL,
        conversation_id=conversation.id,
    )
    assert hits
    assert hits[0]["filename"] == "pgvector.md"


def test_dense_search_ignores_other_embedding_models(session):
    """Cosine distance between vectors from different models is meaningless,
    so a model mismatch must return nothing rather than confident nonsense."""
    db, created = session
    user, conversation = seed(db, created, f"model-{new_id()}@example.com")

    hits = similarity_search(
        db,
        offline_embed("cosine distance"),
        user_id=user.id,
        embedding_model="some-other-model",
        conversation_id=conversation.id,
    )
    assert hits == []


def test_keyword_search_uses_the_generated_column(session):
    db, created = session
    user, conversation = seed(db, created, f"kw-{new_id()}@example.com")

    hits = keyword_search(db, "cross encoder reranker", user_id=user.id, conversation_id=conversation.id)
    assert hits
    assert hits[0]["filename"] == "rerank.md"


def test_keyword_search_survives_hostile_input(session):
    """websearch_to_tsquery must not blow up on operator soup."""
    db, created = session
    user, conversation = seed(db, created, f"hostile-{new_id()}@example.com")

    for query in ["'; DROP TABLE chunks; --", "& | ! ( )", "*" * 200, "\\"]:
        assert isinstance(
            keyword_search(db, query, user_id=user.id, conversation_id=conversation.id), list
        )
    # The table is still there.
    assert db.execute(text("SELECT count(*) FROM chunks")).scalar_one() >= 3


def test_hybrid_retrieval_end_to_end(session):
    db, created = session
    user, conversation = seed(db, created, f"hybrid-{new_id()}@example.com")

    outcome = retrieve_and_rerank(
        db, "how does pgvector rank neighbours?", user_id=user.id, conversation_id=conversation.id
    )
    assert outcome.hits
    assert outcome.dense_count > 0
    assert outcome.hits[0]["filename"] == "pgvector.md"
    assert outcome.mean_score > 0


def test_retrieval_never_crosses_tenants(session):
    """The security property that most needs a real database to verify."""
    db, created = session
    alice, alice_chat = seed(db, created, f"alice-{new_id()}@example.com")
    bob, _ = seed(db, created, f"bob-{new_id()}@example.com")

    alice_hits = retrieve_and_rerank(db, "cosine distance", user_id=alice.id).hits
    bob_hits = retrieve_and_rerank(db, "cosine distance", user_id=bob.id).hits

    alice_ids = {h["document_id"] for h in alice_hits}
    bob_ids = {h["document_id"] for h in bob_hits}
    assert alice_ids and bob_ids
    assert not (alice_ids & bob_ids)

    for hits, owner in ((alice_hits, alice.id), (bob_hits, bob.id)):
        for hit in hits:
            document = db.get(Document, hit["document_id"])
            assert document.user_id == owner

    _ = alice_chat


def test_document_ids_scope_is_enforced_in_sql(session):
    """Even if a caller passes an id it does not own, the SQL filters it out."""
    db, created = session
    alice, _ = seed(db, created, f"scope-a-{new_id()}@example.com")
    bob, _ = seed(db, created, f"scope-b-{new_id()}@example.com")

    bob_document_ids = [
        r[0] for r in db.query(Document.id).filter(Document.user_id == bob.id).all()
    ]
    hits = similarity_search(
        db,
        offline_embed("cosine distance"),
        user_id=alice.id,
        embedding_model=OFFLINE_MODEL,
        document_ids=bob_document_ids,
    )
    assert hits == []
