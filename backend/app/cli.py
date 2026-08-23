"""Operator CLI: `python -m app.cli <command>`."""

import argparse
import getpass
import json
import sys
from pathlib import Path

from app.core.ids import new_id
from app.core.logging import configure_logging, get_logger
from app.db.session import SessionLocal
from app.models.document import STATUS_PENDING, Document
from app.models.user import ROLE_ADMIN, ROLE_USER, User
from app.services.auth import RegistrationError, get_user_by_email, register_user
from app.services.ingest import ingest_document
from app.services.quota import quota_status
from app.services.storage import StorageError, content_hash, save_upload, validate_upload

log = get_logger(__name__)


def cmd_create_user(args: argparse.Namespace) -> int:
    password = args.password or getpass.getpass("password: ")
    db = SessionLocal()
    try:
        user = register_user(
            db,
            args.email,
            password,
            display_name=args.name or "",
            role=ROLE_ADMIN if args.admin else ROLE_USER,
        )
    except RegistrationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        db.close()
    print(json.dumps({"id": user.id, "email": user.email, "role": user.role}, indent=2))
    return 0


def cmd_promote(args: argparse.Namespace) -> int:
    db = SessionLocal()
    try:
        user = get_user_by_email(db, args.email)
        if user is None:
            print(f"error: no user with email {args.email}", file=sys.stderr)
            return 1
        user.role = ROLE_ADMIN
        # Force a re-login so the new role lands in a freshly minted token.
        user.token_version += 1
        db.commit()
        print(f"{user.email} is now an administrator")
        return 0
    finally:
        db.close()


def cmd_ingest(args: argparse.Namespace) -> int:
    path = Path(args.path)
    if not path.is_file():
        print(f"error: {path} is not a file", file=sys.stderr)
        return 1

    db = SessionLocal()
    try:
        user = get_user_by_email(db, args.email)
        if user is None:
            print(f"error: no user with email {args.email}", file=sys.stderr)
            return 1

        data = path.read_bytes()
        try:
            name, mime_type = validate_upload(path.name, "", data)
        except StorageError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1

        document = Document(
            id=new_id(),
            user_id=user.id,
            conversation_id=args.chat,
            filename=name,
            mime_type=mime_type,
            storage_path=save_upload(name, data),
            size_bytes=len(data),
            content_hash=content_hash(data),
            status=STATUS_PENDING,
        )
        db.add(document)
        db.commit()

        chunks = ingest_document(db, document)
        print(json.dumps({"document_id": document.id, "chunks": chunks}, indent=2))
        return 0
    finally:
        db.close()


def cmd_usage(args: argparse.Namespace) -> int:
    db = SessionLocal()
    try:
        user = get_user_by_email(db, args.email)
        if user is None:
            print(f"error: no user with email {args.email}", file=sys.stderr)
            return 1
        print(json.dumps(quota_status(db, user.id), indent=2))
        return 0
    finally:
        db.close()


def cmd_stats(_: argparse.Namespace) -> int:
    from sqlalchemy import func, select

    from app.models.document import Chunk

    db = SessionLocal()
    try:
        # Chunk counts grouped by embedding model: the fastest way to spot an
        # index polluted by a model switch or by offline fallback vectors.
        rows = db.execute(
            select(Chunk.embedding_model, func.count()).group_by(Chunk.embedding_model)
        ).all()
        print(
            json.dumps(
                {
                    "users": db.execute(select(func.count()).select_from(User)).scalar_one(),
                    "documents": db.execute(
                        select(func.count()).select_from(Document)
                    ).scalar_one(),
                    "chunks_by_embedding_model": {(m or "(none)"): c for m, c in rows},
                },
                indent=2,
            )
        )
        return 0
    finally:
        db.close()


def main() -> int:
    configure_logging()
    parser = argparse.ArgumentParser(prog="luna")
    sub = parser.add_subparsers(dest="command", required=True)

    create = sub.add_parser("create-user", help="create an account")
    create.add_argument("email")
    create.add_argument("--password", default=None, help="prompted for if omitted")
    create.add_argument("--name", default=None)
    create.add_argument("--admin", action="store_true")
    create.set_defaults(func=cmd_create_user)

    promote = sub.add_parser("promote", help="grant administrator access")
    promote.add_argument("email")
    promote.set_defaults(func=cmd_promote)

    ingest = sub.add_parser("ingest", help="index a local file for a user")
    ingest.add_argument("path")
    ingest.add_argument("--email", required=True)
    ingest.add_argument("--chat", default=None)
    ingest.set_defaults(func=cmd_ingest)

    usage = sub.add_parser("usage", help="show a user's token usage")
    usage.add_argument("email")
    usage.set_defaults(func=cmd_usage)

    stats = sub.add_parser("stats", help="index health summary")
    stats.set_defaults(func=cmd_stats)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
