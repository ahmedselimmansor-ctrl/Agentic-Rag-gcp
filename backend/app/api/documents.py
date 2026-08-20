from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.ids import new_id
from app.db.session import get_db
from app.models.conversation import Conversation
from app.models.document import Document
from app.schemas.chat import DocumentOut
from app.services.ingest import ingest_document
from app.services.storage import safe_name, save_upload

router = APIRouter(prefix="/api/documents", tags=["documents"])


@router.get("", response_model=list[DocumentOut])
def list_documents(conversation_id: str | None = None, db: Session = Depends(get_db)):
    stmt = select(Document).order_by(Document.created_at.desc())
    if conversation_id:
        stmt = stmt.where(Document.conversation_id == conversation_id)
    return db.execute(stmt).scalars().all()


@router.post("", response_model=DocumentOut)
async def upload_document(
    file: UploadFile = File(...),
    conversation_id: str | None = Form(default=None),
    db: Session = Depends(get_db),
):
    if conversation_id and not db.get(Conversation, conversation_id):
        raise HTTPException(404, "chat not found")
    data = await file.read()
    if not data:
        raise HTTPException(400, "empty file")
    if len(data) > 25 * 1024 * 1024:
        raise HTTPException(413, "file too large (25MB max)")
    name = safe_name(file.filename or "upload.bin")
    path = save_upload(name, data)
    doc = Document(
        id=new_id(),
        conversation_id=conversation_id,
        filename=name,
        mime_type=file.content_type or "application/octet-stream",
        storage_path=path,
        status="processing",
    )
    db.add(doc)
    db.commit()
    try:
        ingest_document(db, doc)
    except Exception as exc:
        db.rollback()
        doc = db.get(Document, doc.id)
        if doc:
            doc.status = "failed"
            db.commit()
        raise HTTPException(502, f"ingest failed: {exc}") from exc
    db.refresh(doc)
    return doc


@router.delete("/{document_id}")
def delete_document(document_id: str, db: Session = Depends(get_db)):
    doc = db.get(Document, document_id)
    if not doc:
        raise HTTPException(404, "document not found")
    db.delete(doc)
    db.commit()
    return {"ok": True}
