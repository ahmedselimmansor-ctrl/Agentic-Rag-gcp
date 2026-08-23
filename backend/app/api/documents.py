from fastapi import (
    APIRouter,
    BackgroundTasks,
    File,
    Form,
    HTTPException,
    Query,
    UploadFile,
    status,
)
from sqlalchemy import select

from app.api.deps import (
    CurrentUser,
    DbSession,
    UploadUser,
    owned_conversation,
    owned_document,
)
from app.config import settings
from app.core.ids import new_id
from app.core.logging import get_logger
from app.models.document import STATUS_PENDING, Document
from app.schemas.chat import DocumentOut
from app.services.ingest import ingest_in_background
from app.services.storage import (
    StorageError,
    content_hash,
    delete_stored,
    save_upload,
    validate_upload,
)

log = get_logger(__name__)

router = APIRouter(prefix="/api/documents", tags=["documents"])


@router.get("", response_model=list[DocumentOut])
def list_documents(
    user: CurrentUser,
    db: DbSession,
    conversation_id: str | None = Query(default=None, max_length=36),
    limit: int = Query(default=100, ge=1, le=500),
):
    stmt = (
        select(Document)
        .where(Document.user_id == user.id)
        .order_by(Document.created_at.desc())
        .limit(limit)
    )
    if conversation_id:
        stmt = stmt.where(Document.conversation_id == conversation_id)
    return db.execute(stmt).scalars().all()


@router.post("", response_model=DocumentOut, status_code=status.HTTP_202_ACCEPTED)
async def upload_document(
    background: BackgroundTasks,
    db: DbSession,
    user: UploadUser,
    file: UploadFile = File(...),
    conversation_id: str | None = Form(default=None),
):
    """Accept an upload and index it out of band.

    Returns 202 with `status="pending"`. Parsing plus embedding a large PDF takes
    far longer than a reasonable request timeout, so the client polls this
    document's status rather than holding the connection open.
    """
    if conversation_id:
        owned_conversation(db, conversation_id, user)

    # Read with a hard ceiling so an oversized upload cannot exhaust memory
    # before the size check runs.
    data = await file.read(settings.max_upload_bytes + 1)
    if len(data) > settings.max_upload_bytes:
        raise HTTPException(
            status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            f"file too large (max {settings.max_upload_bytes // (1024 * 1024)}MB)",
        )

    try:
        name, mime_type = validate_upload(file.filename or "upload.bin", file.content_type or "", data)
    except StorageError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc

    digest = content_hash(data)
    existing = db.execute(
        select(Document).where(Document.user_id == user.id, Document.content_hash == digest).limit(1)
    ).scalar_one_or_none()
    if existing is not None and existing.status == "ready":
        # Same bytes already indexed for this user — reuse instead of paying to
        # embed the file a second time.
        log.info("upload deduplicated", extra={"document_id": existing.id})
        return existing

    try:
        storage_path = save_upload(name, data)
    except Exception as exc:
        log.exception("could not store upload")
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "could not store the file") from exc

    document = Document(
        id=new_id(),
        user_id=user.id,
        conversation_id=conversation_id,
        filename=name,
        mime_type=mime_type,
        storage_path=storage_path,
        size_bytes=len(data),
        content_hash=digest,
        status=STATUS_PENDING,
    )
    db.add(document)
    db.commit()
    db.refresh(document)

    background.add_task(ingest_in_background, document.id)
    return document


@router.get("/{document_id}", response_model=DocumentOut)
def get_document(document_id: str, user: CurrentUser, db: DbSession):
    """Poll this after upload until `status` is `ready` or `failed`."""
    return owned_document(db, document_id, user)


@router.post("/{document_id}/reindex", response_model=DocumentOut, status_code=status.HTTP_202_ACCEPTED)
def reindex_document(
    document_id: str,
    background: BackgroundTasks,
    db: DbSession,
    user: UploadUser,
):
    """Re-run ingestion — needed after switching embedding models."""
    document = owned_document(db, document_id, user)
    for chunk in list(document.chunks):
        db.delete(chunk)
    document.status = STATUS_PENDING
    document.error = ""
    document.chunk_count = 0
    db.commit()
    db.refresh(document)
    background.add_task(ingest_in_background, document.id)
    return document


@router.delete("/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_document(document_id: str, user: CurrentUser, db: DbSession) -> None:
    document = owned_document(db, document_id, user)
    storage_path = document.storage_path
    db.delete(document)
    db.commit()
    # Only after the row is gone, so a storage failure cannot orphan the record.
    delete_stored(storage_path)
