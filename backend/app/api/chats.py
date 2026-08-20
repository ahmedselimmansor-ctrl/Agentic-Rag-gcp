from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.ids import new_id
from app.db.session import get_db
from app.models.conversation import Conversation
from app.models.memory import Memory
from app.models.message import Message
from app.schemas.chat import ConversationOut, MemoryOut, MessageOut, RenameRequest

router = APIRouter(prefix="/api/chats", tags=["chats"])


@router.get("", response_model=list[ConversationOut])
def list_chats(db: Session = Depends(get_db)):
    return db.execute(select(Conversation).order_by(Conversation.updated_at.desc())).scalars().all()


@router.post("", response_model=ConversationOut)
def create_chat(db: Session = Depends(get_db)):
    conv = Conversation(id=new_id(), title="New chat")
    db.add(conv)
    db.commit()
    db.refresh(conv)
    return conv


@router.get("/{chat_id}", response_model=ConversationOut)
def get_chat(chat_id: str, db: Session = Depends(get_db)):
    conv = db.get(Conversation, chat_id)
    if not conv:
        raise HTTPException(404, "chat not found")
    return conv


@router.patch("/{chat_id}", response_model=ConversationOut)
def rename_chat(chat_id: str, body: RenameRequest, db: Session = Depends(get_db)):
    conv = db.get(Conversation, chat_id)
    if not conv:
        raise HTTPException(404, "chat not found")
    conv.title = (body.title or "New chat").strip()[:255]
    db.commit()
    db.refresh(conv)
    return conv


@router.get("/{chat_id}/messages", response_model=list[MessageOut])
def list_messages(chat_id: str, db: Session = Depends(get_db)):
    if not db.get(Conversation, chat_id):
        raise HTTPException(404, "chat not found")
    return (
        db.execute(select(Message).where(Message.conversation_id == chat_id).order_by(Message.created_at))
        .scalars()
        .all()
    )


@router.get("/{chat_id}/memories", response_model=list[MemoryOut])
def list_memories(chat_id: str, db: Session = Depends(get_db)):
    if not db.get(Conversation, chat_id):
        raise HTTPException(404, "chat not found")
    return (
        db.execute(select(Memory).where(Memory.conversation_id == chat_id).order_by(Memory.created_at.desc()))
        .scalars()
        .all()
    )


@router.delete("/{chat_id}")
def delete_chat(chat_id: str, db: Session = Depends(get_db)):
    conv = db.get(Conversation, chat_id)
    if not conv:
        raise HTTPException(404, "chat not found")
    db.delete(conv)
    db.commit()
    return {"ok": True}
