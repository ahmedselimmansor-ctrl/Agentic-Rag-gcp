from sqlalchemy.orm import Session

from app.core.ids import new_id
from app.models.document import Chunk, Document
from app.services.chunking import chunk_pages
from app.services.embeddings import embed_image, embed_texts
from app.services.parsing import parse_file
from app.services.storage import resolve_path


def ingest_document(db: Session, document: Document) -> None:
    pages = parse_file(resolve_path(document.storage_path), document.mime_type)
    pieces = chunk_pages(pages)
    texts = [p["content"] for p in pieces if (p.get("metadata") or {}).get("type") != "image"]
    vectors = embed_texts(texts) if texts else []
    text_i = 0
    for piece in pieces:
        vec = None
        meta = piece.get("metadata") or {}
        if meta.get("type") == "image" and meta.get("path"):
            try:
                vec = embed_image(meta["path"])
            except Exception:
                vec = None
        else:
            if text_i < len(vectors):
                vec = vectors[text_i]
            text_i += 1
        db.add(
            Chunk(
                id=new_id(),
                document_id=document.id,
                content=piece["content"],
                chunk_index=piece["chunk_index"],
                token_count=piece["token_count"],
                meta=meta,
                embedding=vec,
            )
        )
    document.status = "ready"
    db.commit()
