import argparse
from pathlib import Path

from app.core.ids import new_id
from app.db.session import SessionLocal
from app.models.document import Document
from app.services.ingest import ingest_document
from app.services.storage import save_upload


def ingest_path(path: str, conversation_id: str | None = None) -> str:
    p = Path(path)
    data = p.read_bytes()
    stored = save_upload(p.name, data)
    db = SessionLocal()
    doc = Document(
        id=new_id(),
        conversation_id=conversation_id,
        filename=p.name,
        mime_type="application/octet-stream",
        storage_path=stored,
        status="processing",
    )
    db.add(doc)
    db.commit()
    ingest_document(db, doc)
    db.close()
    return doc.id


def main() -> None:
    parser = argparse.ArgumentParser(prog="luna")
    sub = parser.add_subparsers(dest="cmd", required=True)
    ing = sub.add_parser("ingest")
    ing.add_argument("path")
    ing.add_argument("--chat", default=None)
    args = parser.parse_args()
    if args.cmd == "ingest":
        print(ingest_path(args.path, args.chat))


if __name__ == "__main__":
    main()
