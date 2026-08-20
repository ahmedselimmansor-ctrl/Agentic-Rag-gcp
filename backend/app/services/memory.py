from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.config import settings
from app.core.ids import new_id
from app.core.tokens import count_tokens, truncate_to_tokens
from app.core.vectors import as_pgvector
from app.models.conversation import Conversation
from app.models.memory import Memory
from app.models.message import Message
from app.services.embeddings import embed_texts


def load_short_term(db: Session, conversation_id: str) -> list[dict]:
    msgs = (
        db.execute(
            select(Message)
            .where(Message.conversation_id == conversation_id)
            .order_by(Message.created_at.desc())
            .limit(settings.short_term_turns * 2)
        )
        .scalars()
        .all()
    )
    msgs = list(reversed(msgs))
    budget = max(2000, settings.context_window_tokens // 3)
    used = 0
    kept: list[dict] = []
    for m in reversed(msgs):
        n = count_tokens(m.content)
        if used + n > budget and kept:
            break
        kept.append({"role": m.role, "content": m.content})
        used += n
    return list(reversed(kept))


def load_long_term(db: Session, conversation_id: str, query: str, k: int = 5) -> list[str]:
    memories = (
        db.execute(
            select(Memory).where(Memory.conversation_id == conversation_id).order_by(Memory.created_at.desc()).limit(50)
        )
        .scalars()
        .all()
    )
    if not memories:
        return []
    try:
        qv = embed_texts([query])[0]
        sql = text(
            """
            SELECT content, 1 - (embedding <=> CAST(:q AS vector)) AS score
            FROM memories
            WHERE conversation_id = :cid AND embedding IS NOT NULL
            ORDER BY embedding <=> CAST(:q AS vector)
            LIMIT :k
            """
        )
        with db.begin_nested():
            rows = db.execute(sql, {"q": as_pgvector(qv), "cid": conversation_id, "k": k}).mappings().all()
        if rows:
            return [r["content"] for r in rows]
    except Exception:
        pass
    return [m.content for m in memories[:k]]


def maybe_summarize(db: Session, conversation: Conversation, messages: list[dict]) -> str:
    if conversation is None:
        return ""
    older = _overflow_text(db, conversation.id, messages)
    if older and settings.openai_api_key:
        try:
            summary = _llm_summary(conversation.summary, older)
            conversation.summary = truncate_to_tokens(summary, 800)
            db.add(conversation)
        except Exception:
            pass
    if not conversation.summary:
        return ""
    return truncate_to_tokens(conversation.summary, 800)


def _overflow_text(db: Session, conversation_id: str, kept: list[dict]) -> str:
    all_msgs = (
        db.execute(
            select(Message)
            .where(Message.conversation_id == conversation_id)
            .order_by(Message.created_at)
        )
        .scalars()
        .all()
    )
    kept_n = len(kept)
    overflow = all_msgs[:-kept_n] if kept_n and len(all_msgs) > kept_n + 4 else []
    if not overflow:
        return ""
    return "\n".join(f"{m.role}: {m.content}" for m in overflow[-20:])


def _llm_summary(existing: str, overflow: str) -> str:
    from openai import OpenAI

    client = OpenAI(api_key=settings.openai_api_key, base_url=settings.openai_base_url)
    prompt = (
        "Update the running conversation summary. Keep facts, preferences, and open tasks.\n\n"
        f"Current summary:\n{existing or '(empty)'}\n\nOlder turns:\n{overflow[:6000]}"
    )
    res = client.chat.completions.create(
        model=settings.openai_model,
        messages=[{"role": "user", "content": prompt}],
    )
    return (res.choices[0].message.content or existing or "").strip()


def persist_long_term(db: Session, conversation_id: str, facts: list[str]) -> None:
    if not facts:
        return
    try:
        vectors = embed_texts(facts)
    except Exception:
        vectors = [None] * len(facts)
    for fact, vec in zip(facts, vectors, strict=False):
        db.add(
            Memory(
                id=new_id(),
                conversation_id=conversation_id,
                kind="long_term",
                content=fact,
                importance=0.6,
                embedding=vec,
            )
        )


def extract_facts(user: str, assistant: str) -> list[str]:
    facts = []
    markers = ("my name is", "i prefer", "i work", "remember that", "i am")
    for line in (user or "").split("."):
        s = line.strip()
        if any(m in s.lower() for m in markers) and 8 < len(s) < 240:
            facts.append(s)
    return facts[:3]
