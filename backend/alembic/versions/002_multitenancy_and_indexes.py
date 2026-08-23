"""multi-tenancy, embedding provenance, full-text and vector indexes

Revision ID: 002_multitenancy
Revises: 001_initial
Create Date: 2026-08-23

Safe on both an empty database and one with existing rows. Where a new column
must end up NOT NULL, it is added nullable, backfilled, then constrained.

Pre-existing rows have no owner, so they are attached to a placeholder account
(`migrated@localhost`, login disabled). That account is only created when there
is actually data to attach, so a fresh deployment does not get a stray user.
Re-home or delete those rows before opening the service to real traffic.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "002_multitenancy"
down_revision: str | None = "001_initial"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

EMBEDDING_DIM = 768
LEGACY_USER_ID = "00000000-0000-0000-0000-000000000001"
LEGACY_EMAIL = "migrated@localhost"


def upgrade() -> None:
    conn = op.get_bind()

    # ── users ───────────────────────────────────────────────────────────────
    op.create_table(
        "users",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("email", sa.String(320), nullable=False),
        sa.Column("password_hash", sa.String(255), nullable=False),
        sa.Column("display_name", sa.String(120), nullable=False, server_default=""),
        sa.Column("role", sa.String(32), nullable=False, server_default="user"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("token_version", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_users_email", "users", ["email"], unique=True)

    has_rows = bool(
        conn.execute(
            sa.text(
                "SELECT 1 WHERE EXISTS (SELECT 1 FROM conversations) "
                "OR EXISTS (SELECT 1 FROM documents) "
                "OR EXISTS (SELECT 1 FROM memories) "
                "OR EXISTS (SELECT 1 FROM traces) LIMIT 1"
            )
        ).scalar()
    )
    if has_rows:
        # '!' is not a valid scheme prefix for our verifier, so no password can
        # ever match this hash — the account exists purely to own orphan rows.
        conn.execute(
            sa.text(
                "INSERT INTO users (id, email, password_hash, display_name, role, is_active) "
                "VALUES (:id, :email, '!disabled', 'Migrated data', 'user', false) "
                "ON CONFLICT (email) DO NOTHING"
            ),
            {"id": LEGACY_USER_ID, "email": LEGACY_EMAIL},
        )

    # ── owner columns ───────────────────────────────────────────────────────
    for table in ("conversations", "documents", "memories", "traces"):
        op.add_column(table, sa.Column("user_id", sa.String(36), nullable=True))
        if has_rows:
            conn.execute(
                sa.text(f"UPDATE {table} SET user_id = :uid WHERE user_id IS NULL"),
                {"uid": LEGACY_USER_ID},
            )
        op.alter_column(table, "user_id", nullable=False)
        op.create_foreign_key(
            f"fk_{table}_user_id", table, "users", ["user_id"], ["id"], ondelete="CASCADE"
        )
        op.create_index(f"ix_{table}_user_id", table, ["user_id"])

    # ── new columns ─────────────────────────────────────────────────────────
    op.add_column("documents", sa.Column("size_bytes", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("documents", sa.Column("content_hash", sa.String(64), nullable=False, server_default=""))
    op.add_column("documents", sa.Column("error", sa.Text(), nullable=False, server_default=""))
    op.add_column("documents", sa.Column("chunk_count", sa.Integer(), nullable=False, server_default="0"))

    op.add_column("chunks", sa.Column("embedding_model", sa.String(128), nullable=False, server_default=""))
    op.add_column("chunks", sa.Column("embedding_dim", sa.Integer(), nullable=False, server_default="0"))
    # Existing vectors came from whatever model was configured at the time and
    # cannot be identified retroactively. Marking them 'legacy-unknown' excludes
    # them from dense search (which matches on embedding_model) instead of
    # silently mixing incomparable vectors into results. Reindex to restore them.
    conn.execute(
        sa.text(
            "UPDATE chunks SET embedding_model = 'legacy-unknown', embedding_dim = :dim "
            "WHERE embedding IS NOT NULL AND embedding_model = ''"
        ),
        {"dim": EMBEDDING_DIM},
    )

    op.add_column("memories", sa.Column("embedding_model", sa.String(128), nullable=False, server_default=""))
    conn.execute(
        sa.text(
            "UPDATE memories SET embedding_model = 'legacy-unknown' "
            "WHERE embedding IS NOT NULL AND embedding_model = ''"
        )
    )

    op.add_column("messages", sa.Column("tokens_in", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("messages", sa.Column("tokens_out", sa.Integer(), nullable=False, server_default="0"))

    op.add_column("traces", sa.Column("request_id", sa.String(64), nullable=False, server_default=""))
    op.add_column("traces", sa.Column("rewritten_query", sa.Text(), nullable=False, server_default=""))
    op.add_column("traces", sa.Column("tools_used", postgresql.JSONB(), nullable=True))
    op.add_column("traces", sa.Column("retrieval_ms", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("traces", sa.Column("generation_ms", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("traces", sa.Column("degraded", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("traces", sa.Column("error", sa.Text(), nullable=False, server_default=""))

    # ── full-text search ────────────────────────────────────────────────────
    # A stored generated column, so the GIN index is usable. The old query
    # computed to_tsvector(content) per row, which forced a sequential scan of
    # every chunk on every keyword search.
    op.execute(
        "ALTER TABLE chunks ADD COLUMN content_tsv tsvector "
        "GENERATED ALWAYS AS (to_tsvector('english', content)) STORED"
    )
    op.execute("CREATE INDEX ix_chunks_content_tsv ON chunks USING GIN (content_tsv)")

    # ── vector indexes ──────────────────────────────────────────────────────
    # Rebuild the chunk index with tuned build parameters. m=16 is the community
    # default; ef_construction=200 buys recall for a slower one-off build.
    op.execute("DROP INDEX IF EXISTS chunks_embedding_idx")
    op.execute(
        "CREATE INDEX ix_chunks_embedding_hnsw ON chunks "
        "USING hnsw (embedding vector_cosine_ops) WITH (m = 16, ef_construction = 200)"
    )
    # memories.embedding was queried by cosine distance with no index at all.
    op.execute(
        "CREATE INDEX ix_memories_embedding_hnsw ON memories "
        "USING hnsw (embedding vector_cosine_ops) WITH (m = 16, ef_construction = 200)"
    )

    # ── supporting indexes ──────────────────────────────────────────────────
    op.create_index("ix_chunks_document_id", "chunks", ["document_id"])
    op.create_index("ix_messages_conversation_created", "messages", ["conversation_id", "created_at"])
    op.create_index("ix_conversations_user_updated", "conversations", ["user_id", "updated_at"])
    op.create_index("ix_documents_user_created", "documents", ["user_id", "created_at"])
    op.create_index("ix_documents_conversation_id", "documents", ["conversation_id"])
    op.create_index("ix_documents_user_hash", "documents", ["user_id", "content_hash"])
    op.create_index("ix_memories_user_created", "memories", ["user_id", "created_at"])
    op.create_index("ix_memories_conversation_id", "memories", ["conversation_id"])
    op.create_index("ix_traces_user_created", "traces", ["user_id", "created_at"])
    op.create_index("ix_traces_conversation_id", "traces", ["conversation_id"])


def downgrade() -> None:
    for name, table in [
        ("ix_traces_conversation_id", "traces"),
        ("ix_traces_user_created", "traces"),
        ("ix_memories_conversation_id", "memories"),
        ("ix_memories_user_created", "memories"),
        ("ix_documents_user_hash", "documents"),
        ("ix_documents_conversation_id", "documents"),
        ("ix_documents_user_created", "documents"),
        ("ix_conversations_user_updated", "conversations"),
        ("ix_messages_conversation_created", "messages"),
        ("ix_chunks_document_id", "chunks"),
    ]:
        op.drop_index(name, table_name=table)

    op.execute("DROP INDEX IF EXISTS ix_memories_embedding_hnsw")
    op.execute("DROP INDEX IF EXISTS ix_chunks_embedding_hnsw")
    op.execute(
        "CREATE INDEX chunks_embedding_idx ON chunks USING hnsw (embedding vector_cosine_ops)"
    )
    op.execute("DROP INDEX IF EXISTS ix_chunks_content_tsv")
    op.execute("ALTER TABLE chunks DROP COLUMN IF EXISTS content_tsv")

    for column in ("error", "degraded", "generation_ms", "retrieval_ms", "tools_used", "rewritten_query", "request_id"):
        op.drop_column("traces", column)
    op.drop_column("messages", "tokens_out")
    op.drop_column("messages", "tokens_in")
    op.drop_column("memories", "embedding_model")
    op.drop_column("chunks", "embedding_dim")
    op.drop_column("chunks", "embedding_model")
    for column in ("chunk_count", "error", "content_hash", "size_bytes"):
        op.drop_column("documents", column)

    for table in ("traces", "memories", "documents", "conversations"):
        op.drop_index(f"ix_{table}_user_id", table_name=table)
        op.drop_constraint(f"fk_{table}_user_id", table, type_="foreignkey")
        op.drop_column(table, "user_id")

    op.drop_index("ix_users_email", table_name="users")
    op.drop_table("users")
