"""Column types with SQLite variants.

Production runs on Postgres and uses JSONB plus a real pgvector column. The test
suite runs on SQLite so the API, auth and tenancy layers are verifiable with no
services running.

`with_variant` keeps one model definition serving both: SQLAlchemy emits JSONB
and `vector(n)` against Postgres and plain JSON against SQLite. Vector *search*
is Postgres-only regardless — those tests are skipped unless
`TEST_DATABASE_URL` points at a real Postgres with pgvector.
"""

from pgvector.sqlalchemy import Vector
from sqlalchemy import JSON
from sqlalchemy.dialects.postgresql import JSONB

JSONColumn = JSONB().with_variant(JSON(), "sqlite")


def VectorColumn(dim: int):  # noqa: N802 - reads as a type constructor at the call site
    return Vector(dim).with_variant(JSON(), "sqlite")
