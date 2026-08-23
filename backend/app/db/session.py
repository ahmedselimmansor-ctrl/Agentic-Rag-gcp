from collections.abc import Generator

from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import settings


class Base(DeclarativeBase):
    pass


def _engine_kwargs() -> dict:
    kwargs: dict = {
        "pool_pre_ping": True,
        "pool_recycle": settings.db_pool_recycle,
        "future": True,
    }
    if settings.database_url.startswith("sqlite"):
        # Used by the test suite. A file-backed SQLite DB has no pool tuning and
        # needs same-thread checks off because TestClient runs handlers in threads.
        kwargs["connect_args"] = {"check_same_thread": False}
        return kwargs
    kwargs.update(
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_timeout=settings.db_pool_timeout,
        # A chat stream holds its connection for the whole generation. Naming the
        # app helps correlate a stuck stream with a pg_stat_activity row.
        connect_args={"application_name": f"{settings.app_name}-{settings.app_env}"},
    )
    return kwargs


engine = create_engine(settings.database_url, **_engine_kwargs())
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


if not settings.database_url.startswith("sqlite"):

    @event.listens_for(engine, "connect")
    def _set_search_params(dbapi_connection, connection_record) -> None:  # noqa: ANN001
        """Set HNSW probe width once per physical connection.

        hnsw.ef_search trades recall for latency and only applies to the session
        it is set in, so setting it per-connection is the only way it reliably
        holds for pooled requests.
        """
        with dbapi_connection.cursor() as cur:
            cur.execute(f"SET hnsw.ef_search = {int(settings.hnsw_ef_search)}")
        dbapi_connection.commit()


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def check_database() -> None:
    """Raises if the database is unreachable. Used by the readiness probe."""
    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))


def dispose_engine() -> None:
    engine.dispose()
