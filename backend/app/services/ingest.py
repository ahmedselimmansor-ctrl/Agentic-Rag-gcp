"""Document ingestion: parse -> chunk -> embed -> persist.

Runs out of band (see `app.api.documents`), because embedding a large PDF takes
far longer than a sane HTTP timeout. Status transitions on the `documents` row
are the contract the UI polls:

    pending -> processing -> ready | failed
"""

from sqlalchemy.orm import Session

from app.core.ids import new_id
from app.core.logging import get_logger
from app.models.document import (
    STATUS_FAILED,
    STATUS_PROCESSING,
    STATUS_READY,
    Chunk,
    Document,
)
from app.services.chunking import chunk_pages
from app.services.embeddings import EmbeddingError, embed_image, embed_texts
from app.services.parsing import ParsingError, parse_file
from app.services.storage import StorageError, resolve_path

log = get_logger(__name__)


def ingest_document(db: Session, document: Document) -> int:
    """Parse and index a document. Returns the chunk count. Raises on failure.

    The caller owns status bookkeeping for the failure path; this function marks
    `processing` on entry and `ready` on success so a crash mid-run leaves an
    honest `processing` row rather than a false `ready`.
    """
    document.status = STATUS_PROCESSING
    db.commit()

    local_path = resolve_path(document.storage_path)
    pages = parse_file(local_path, document.mime_type)
    pieces = chunk_pages(pages)
    if not pieces:
        raise ParsingError("document produced no chunks")

    text_indices = [
        i for i, p in enumerate(pieces) if (p.get("metadata") or {}).get("type") != "image"
    ]
    vectors: list[list[float]] = []
    model = ""
    dim = 0

    if text_indices:
        result = embed_texts([pieces[i]["content"] for i in text_indices])
        vectors, model, dim = result.vectors, result.model, result.dim
        if len(vectors) != len(text_indices):
            raise EmbeddingError(
                f"embedded {len(vectors)} vectors for {len(text_indices)} text chunks"
            )

    # Positional map, so an image chunk in the middle cannot shift text vectors
    # onto the wrong chunk — the previous counter-based version could.
    vector_by_piece = dict(zip(text_indices, vectors, strict=True))

    for i, piece in enumerate(pieces):
        meta = piece.get("metadata") or {}
        vector = vector_by_piece.get(i)
        chunk_model, chunk_dim = model, dim

        if meta.get("type") == "image" and meta.get("path"):
            try:
                image_result = embed_image(meta["path"])
                vector = image_result.vectors[0] if image_result.vectors else None
                chunk_model, chunk_dim = image_result.model, image_result.dim
            except (EmbeddingError, StorageError, OSError):
                # An unembeddable image still gets a searchable text placeholder.
                log.warning(
                    "could not embed image chunk",
                    extra={"document_id": document.id, "chunk_index": i},
                    exc_info=True,
                )
                vector = None

        db.add(
            Chunk(
                id=new_id(),
                document_id=document.id,
                content=piece["content"],
                chunk_index=piece["chunk_index"],
                token_count=piece["token_count"],
                meta=meta,
                embedding=vector,
                embedding_model=chunk_model if vector is not None else "",
                embedding_dim=chunk_dim if vector is not None else 0,
            )
        )

    document.status = STATUS_READY
    document.chunk_count = len(pieces)
    document.error = ""
    db.commit()

    log.info(
        "document ingested",
        extra={
            "document_id": document.id,
            "chunks": len(pieces),
            "embedding_model": model,
            "embedded": len(vectors),
        },
    )
    return len(pieces)


def ingest_in_background(document_id: str) -> None:
    """Entry point for `BackgroundTasks`. Owns its own session and never raises.

    A background task that raises would be swallowed by Starlette, leaving the
    row stuck in `processing` forever; here every outcome is written down.
    """
    from app.db.session import SessionLocal

    db = SessionLocal()
    try:
        document = db.get(Document, document_id)
        if document is None:
            log.error("ingest target vanished", extra={"document_id": document_id})
            return
        try:
            ingest_document(db, document)
        except Exception as exc:
            db.rollback()
            document = db.get(Document, document_id)
            if document is not None:
                document.status = STATUS_FAILED
                document.error = str(exc)[:1000]
                db.commit()
            log.exception("ingest failed", extra={"document_id": document_id})
    finally:
        db.close()
