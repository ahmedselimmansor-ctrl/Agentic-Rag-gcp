import json
import queue
import threading
from collections.abc import Iterator

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy import func

from app.api.deps import (
    ChatUser,
    DbSession,
    owned_conversation,
    owned_document_ids,
    stream_limiter,
)
from app.config import settings
from app.core.ids import new_id
from app.core.logging import get_logger, request_id_var, user_id_var
from app.db.session import SessionLocal
from app.graph.agent import run_agent
from app.models.conversation import Conversation
from app.models.document import Document
from app.models.message import Message
from app.schemas.chat import ChatRequest
from app.services.quota import QuotaExceeded, check_quota

log = get_logger(__name__)

router = APIRouter(prefix="/api/chat", tags=["chat"])

# Proxies (nginx, Cloud Run's frontend) drop a connection that goes quiet. A
# comment frame every 15s keeps it open while the model is still thinking.
HEARTBEAT_SECONDS = 15.0
DEFAULT_TITLE = "New chat"


def _title_from(message: str) -> str:
    line = " ".join((message or "").split())
    return line[:60] or DEFAULT_TITLE


def _sse(payload: dict) -> str:
    return f"data: {json.dumps(payload, default=str, ensure_ascii=False)}\n\n"


@router.post("/stream")
def stream_chat(body: ChatRequest, request: Request, db: DbSession, user: ChatUser):
    try:
        check_quota(db, user.id)
    except QuotaExceeded as exc:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            f"daily token quota exhausted ({exc.used}/{exc.limit}); resets on a rolling 24h window",
        ) from exc

    # Cap simultaneous streams so one client cannot pin every worker thread and
    # every pooled database connection.
    if not stream_limiter.acquire(user.id):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            f"at most {settings.max_concurrent_streams_per_user} concurrent chats per user",
        )

    try:
        conversation = _resolve_conversation(db, body, user)
        document_ids = owned_document_ids(db, body.document_ids, user)
        image_path = _image_for(db, document_ids, user.id)

        user_message = Message(
            id=new_id(),
            conversation_id=conversation.id,
            role="user",
            content=body.message,
        )
        db.add(user_message)
        db.commit()

        conversation_id = conversation.id
        conversation_title = conversation.title
        message_id = user_message.id
    except Exception:
        stream_limiter.release(user.id)
        raise

    return StreamingResponse(
        _event_stream(
            request=request,
            user_id=user.id,
            request_id=request_id_var.get(),
            conversation_id=conversation_id,
            conversation_title=conversation_title,
            message_id=message_id,
            body=body,
            document_ids=document_ids,
            image_path=image_path,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


def _resolve_conversation(db, body: ChatRequest, user) -> Conversation:
    if body.conversation_id:
        conversation = owned_conversation(db, body.conversation_id, user)
        if conversation.title == DEFAULT_TITLE:
            conversation.title = _title_from(body.message)
            db.commit()
        return conversation

    conversation = Conversation(
        id=new_id(), user_id=user.id, title=_title_from(body.message)
    )
    db.add(conversation)
    db.commit()
    db.refresh(conversation)
    return conversation


def _image_for(db, document_ids: list[str], user_id: str) -> str | None:
    """Pick the newest owned image among the attached documents.

    The path comes from the database, never from the request, which is what
    makes the old arbitrary-file-read unreachable.
    """
    if not document_ids:
        return None
    document = (
        db.query(Document)
        .filter(
            Document.id.in_(document_ids),
            Document.user_id == user_id,
            Document.mime_type.like("image/%"),
        )
        .order_by(Document.created_at.desc())
        .first()
    )
    return document.storage_path if document else None


def _event_stream(
    *,
    request: Request,
    user_id: str,
    request_id: str,
    conversation_id: str,
    conversation_title: str,
    message_id: str,
    body: ChatRequest,
    document_ids: list[str],
    image_path: str | None,
) -> Iterator[str]:
    """Drive the agent on a worker thread and multiplex heartbeats into the stream.

    The agent runs in a thread so this generator can keep emitting keepalives
    while a slow model call is in flight; a plain `for event in run_agent(...)`
    blocks and the connection dies mid-thought.
    """
    # ContextVars do not cross the thread boundary, so re-bind them for logging.
    request_id_var.set(request_id)
    user_id_var.set(user_id)

    events: queue.Queue = queue.Queue(maxsize=256)
    disconnected = threading.Event()
    sentinel = object()

    def produce() -> None:
        request_id_var.set(request_id)
        user_id_var.set(user_id)
        session = SessionLocal()
        try:
            for event in run_agent(
                session,
                {
                    "user_id": user_id,
                    "conversation_id": conversation_id,
                    "current_message_id": message_id,
                    "query": body.message,
                    "web_search_enabled": body.web_search,
                    "document_ids": document_ids,
                    "image_path": image_path,
                },
                is_disconnected=disconnected.is_set,
            ):
                events.put(event)
        except Exception as exc:
            log.exception("chat stream failed")
            events.put({"type": "error", "content": f"chat failed: {exc}"[:500]})
        finally:
            session.close()
            events.put(sentinel)

    worker = threading.Thread(target=produce, name=f"chat-{conversation_id[:8]}", daemon=True)
    worker.start()

    answer: list[str] = []
    sources: list[dict] = []
    web_results: list[dict] = []
    totals = {"tokens_in": 0, "tokens_out": 0}

    try:
        yield _sse({"type": "conversation", "id": conversation_id, "title": conversation_title})
        while True:
            try:
                event = events.get(timeout=HEARTBEAT_SECONDS)
            except queue.Empty:
                # SSE comment frame: keeps proxies from closing an idle stream and
                # is ignored by EventSource clients.
                yield ": keepalive\n\n"
                continue

            if event is sentinel:
                break
            if event.get("type") == "token":
                answer.append(event.get("content") or "")
            elif event.get("type") == "sources":
                sources = event.get("sources") or []
            elif event.get("type") == "tool" and event.get("results"):
                web_results = event["results"]
            elif event.get("type") == "done":
                totals["tokens_in"] = event.get("tokens_in", 0)
                totals["tokens_out"] = event.get("tokens_out", 0)
            yield _sse(event)
    except GeneratorExit:
        # The client hung up. Signal the worker so it stops paying for tokens.
        disconnected.set()
        log.info("client disconnected", extra={"conversation_id": conversation_id})
        raise
    finally:
        disconnected.set()
        stream_limiter.release(user_id)

    message = _persist_answer(
        conversation_id, "".join(answer), sources, web_results, totals
    )
    if message:
        yield _sse({"type": "message", "id": message})
    yield "data: [DONE]\n\n"


def _persist_answer(
    conversation_id: str,
    answer: str,
    sources: list[dict],
    web_results: list[dict],
    totals: dict,
) -> str | None:
    """Write the assistant turn on a fresh session.

    Separate from the agent's session so a rolled-back agent transaction cannot
    take the user-visible message down with it.
    """
    payload: dict = {}
    if sources:
        payload["items"] = sources
    if web_results:
        payload["web"] = web_results

    session = SessionLocal()
    try:
        message = Message(
            id=new_id(),
            conversation_id=conversation_id,
            role="assistant",
            content=answer or "I was not able to generate a response.",
            sources=payload or None,
            tokens_in=totals.get("tokens_in", 0),
            tokens_out=totals.get("tokens_out", 0),
        )
        session.add(message)
        session.query(Conversation).filter(Conversation.id == conversation_id).update(
            {"updated_at": func.now()}
        )
        session.commit()
        return message.id
    except Exception:
        log.exception("could not persist assistant message")
        session.rollback()
        return None
    finally:
        session.close()
