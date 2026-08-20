import json

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.ids import new_id
from app.db.session import SessionLocal, get_db
from app.graph.agent import run_agent
from app.models.conversation import Conversation
from app.models.document import Document
from app.models.message import Message
from app.schemas.chat import ChatRequest

router = APIRouter(prefix="/api/chat", tags=["chat"])


def _title(text: str) -> str:
    line = " ".join((text or "").split())
    return (line[:60] or "New chat")


def _sse(payload: dict) -> str:
    return f"data: {json.dumps(payload, default=str, ensure_ascii=False)}\n\n"


@router.post("/stream")
def stream_chat(body: ChatRequest, db: Session = Depends(get_db)):
    if not (body.message or "").strip():
        raise HTTPException(400, "message required")

    conv = db.get(Conversation, body.conversation_id) if body.conversation_id else None
    if not conv:
        conv = Conversation(id=new_id(), title=_title(body.message))
        db.add(conv)
        db.commit()
    elif conv.title == "New chat":
        conv.title = _title(body.message)
        db.add(conv)
        db.commit()

    user_msg = Message(
        id=new_id(),
        conversation_id=conv.id,
        role="user",
        content=body.message,
    )
    db.add(user_msg)
    db.commit()

    image_path = body.image_path
    if not image_path and body.document_ids:
        doc = db.get(Document, body.document_ids[-1])
        if doc and (doc.mime_type or "").startswith("image/"):
            image_path = doc.storage_path

    def gen():
        session = SessionLocal()
        try:
            live = session.get(Conversation, conv.id)
            yield _sse({"type": "conversation", "id": conv.id, "title": conv.title})
            answer = []
            sources = []
            web = []
            try:
                for ev in run_agent(
                    session,
                    {
                        "conversation_id": conv.id,
                        "query": body.message,
                        "web_search_enabled": body.web_search,
                        "document_ids": body.document_ids or [],
                        "image_path": image_path,
                    },
                ):
                    if ev.get("type") == "token":
                        answer.append(ev.get("content") or "")
                    if ev.get("type") == "sources":
                        sources = ev.get("sources") or []
                    if ev.get("type") == "tool" and ev.get("results"):
                        web = ev.get("results") or []
                    yield _sse(ev)
            except Exception as exc:
                yield _sse({"type": "error", "content": str(exc)})
            payload = {}
            if sources:
                payload["items"] = sources
            if web:
                payload["web"] = web
            assistant = Message(
                id=new_id(),
                conversation_id=conv.id,
                role="assistant",
                content="".join(answer) or "I could not generate a response.",
                sources=payload or None,
            )
            try:
                session.add(assistant)
                if live:
                    live.updated_at = func.now()
                    session.add(live)
                session.commit()
            except Exception:
                session.rollback()
                session.add(
                    Message(
                        id=assistant.id,
                        conversation_id=conv.id,
                        role="assistant",
                        content=assistant.content,
                        sources=assistant.sources,
                    )
                )
                session.commit()
            yield _sse({"type": "message", "id": assistant.id})
            yield "data: [DONE]\n\n"
        finally:
            session.close()

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"},
    )
