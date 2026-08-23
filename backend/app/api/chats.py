from fastapi import APIRouter, Query, status
from sqlalchemy import select

from app.api.deps import CurrentUser, DbSession, owned_conversation
from app.core.ids import new_id
from app.models.conversation import Conversation
from app.models.memory import Memory
from app.models.message import Message
from app.schemas.chat import ConversationOut, MemoryOut, MessageOut, RenameRequest

router = APIRouter(prefix="/api/chats", tags=["chats"])


@router.get("", response_model=list[ConversationOut])
def list_chats(
    user: CurrentUser,
    db: DbSession,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
):
    return (
        db.execute(
            select(Conversation)
            .where(Conversation.user_id == user.id)
            .order_by(Conversation.updated_at.desc())
            .limit(limit)
            .offset(offset)
        )
        .scalars()
        .all()
    )


@router.post("", response_model=ConversationOut, status_code=status.HTTP_201_CREATED)
def create_chat(user: CurrentUser, db: DbSession):
    conversation = Conversation(id=new_id(), user_id=user.id, title="New chat")
    db.add(conversation)
    db.commit()
    db.refresh(conversation)
    return conversation


@router.get("/{chat_id}", response_model=ConversationOut)
def get_chat(chat_id: str, user: CurrentUser, db: DbSession):
    return owned_conversation(db, chat_id, user)


@router.patch("/{chat_id}", response_model=ConversationOut)
def rename_chat(chat_id: str, body: RenameRequest, user: CurrentUser, db: DbSession):
    conversation = owned_conversation(db, chat_id, user)
    conversation.title = body.title
    db.commit()
    db.refresh(conversation)
    return conversation


@router.get("/{chat_id}/messages", response_model=list[MessageOut])
def list_messages(
    chat_id: str,
    user: CurrentUser,
    db: DbSession,
    limit: int = Query(default=500, ge=1, le=1000),
):
    owned_conversation(db, chat_id, user)
    return (
        db.execute(
            select(Message)
            .where(Message.conversation_id == chat_id)
            .order_by(Message.created_at)
            .limit(limit)
        )
        .scalars()
        .all()
    )


@router.get("/{chat_id}/memories", response_model=list[MemoryOut])
def list_memories(chat_id: str, user: CurrentUser, db: DbSession):
    owned_conversation(db, chat_id, user)
    return (
        db.execute(
            select(Memory)
            .where(Memory.conversation_id == chat_id, Memory.user_id == user.id)
            .order_by(Memory.created_at.desc())
            .limit(200)
        )
        .scalars()
        .all()
    )


@router.delete("/{chat_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_chat(chat_id: str, user: CurrentUser, db: DbSession) -> None:
    conversation = owned_conversation(db, chat_id, user)
    db.delete(conversation)
    db.commit()
