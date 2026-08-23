"""Conversation memory: short-term window, rolling summary, long-term facts.

All three are scoped to the owning user. Long-term recall additionally matches on
`embedding_model`, for the same reason retrieval does: vectors from different
models are not comparable.
"""

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.config import settings
from app.core.ids import new_id
from app.core.logging import get_logger
from app.core.tokens import count_tokens, truncate_to_tokens
from app.core.vectors import as_pgvector
from app.models.conversation import Conversation
from app.models.memory import Memory
from app.models.message import Message
from app.services.embeddings import EmbeddingError, current_model, embed_texts
from app.services.generation import complete_text

log = get_logger(__name__)

_SUMMARY_TOKEN_LIMIT = 800
# Summarise only once there is meaningfully more history than the window keeps.
_SUMMARY_TRIGGER_OVERFLOW = 4
_MAX_FACTS_PER_TURN = 3

_FACT_PROMPT = """Extract durable facts about the user from this exchange.

Include only stable, reusable information: their name, role, employer, stated
preferences, ongoing projects, constraints. Exclude anything specific to this
one question, anything about the assistant, and anything you are unsure of.

Return one fact per line, no numbering, no preamble. Return nothing at all if
there are no durable facts.

User: {user}
Assistant: {assistant}"""

# Heuristic fallback when no model is available.
_FACT_MARKERS = (
    "my name is",
    "i prefer",
    "i work",
    "i am working",
    "remember that",
    "i always",
    "i never",
    "call me",
    "my team",
    "my company",
)


def load_short_term(db: Session, conversation_id: str, exclude_message_id: str | None = None) -> list[dict]:
    """Recent turns, newest-bounded by both turn count and a token budget.

    `exclude_message_id` drops the turn currently being answered — the caller
    passes it explicitly instead of the old `history[:-1]` slice, which silently
    dropped a real turn whenever the ordering assumption did not hold.
    """
    stmt = (
        select(Message)
        .where(Message.conversation_id == conversation_id)
        .order_by(Message.created_at.desc(), Message.id.desc())
        .limit(settings.short_term_turns * 2)
    )
    if exclude_message_id:
        stmt = stmt.where(Message.id != exclude_message_id)

    messages = list(db.execute(stmt).scalars().all())

    budget = max(2000, settings.context_window_tokens // 3)
    used = 0
    kept: list[dict] = []
    # `messages` is newest-first, so walking it forwards fills from the most
    # recent turn backwards until the budget runs out.
    for message in messages:
        cost = count_tokens(message.content)
        if used + cost > budget and kept:
            break
        kept.append({"role": message.role, "content": message.content})
        used += cost
    kept.reverse()
    return kept


def load_long_term(db: Session, user_id: str, conversation_id: str, query: str, k: int = 5) -> list[str]:
    """Semantically nearest stored facts for this user, newest as a fallback."""
    model = current_model()
    try:
        embedded = embed_texts([query])
    except EmbeddingError:
        log.warning("memory recall falling back to recency: query embedding failed")
        embedded = None

    if embedded is not None and embedded.vectors:
        sql = text(
            """
            SELECT content
            FROM memories
            WHERE user_id = :uid
              AND (conversation_id = :cid OR conversation_id IS NULL)
              AND embedding IS NOT NULL
              AND embedding_model = :emodel
            ORDER BY embedding <=> CAST(:q AS vector)
            LIMIT :k
            """
        )
        try:
            rows = db.execute(
                sql,
                {
                    "q": as_pgvector(embedded.vectors[0]),
                    "uid": user_id,
                    "cid": conversation_id,
                    "emodel": embedded.model,
                    "k": k,
                },
            ).mappings().all()
            if rows:
                return [r["content"] for r in rows]
        except Exception:
            log.warning("memory vector recall failed; using recency", exc_info=True)
            db.rollback()

    recent = (
        db.execute(
            select(Memory.content)
            .where(Memory.user_id == user_id)
            .where((Memory.conversation_id == conversation_id) | (Memory.conversation_id.is_(None)))
            .order_by(Memory.created_at.desc())
            .limit(k)
        )
        .scalars()
        .all()
    )
    _ = model
    return list(recent)


def maybe_summarize(db: Session, conversation: Conversation, kept: list[dict]) -> str:
    """Roll older turns into `conversation.summary` once they fall out of the window."""
    if conversation is None:
        return ""

    overflow = _overflow_text(db, conversation.id, len(kept))
    if overflow and settings.generation_configured:
        prompt = (
            "Update the running summary of this conversation. Keep facts, "
            "decisions, preferences and open tasks. Be concise.\n\n"
            f"Current summary:\n{conversation.summary or '(empty)'}\n\n"
            f"Older turns:\n{overflow}"
        )
        updated = complete_text(prompt, max_tokens=_SUMMARY_TOKEN_LIMIT)
        if updated:
            conversation.summary = truncate_to_tokens(updated, _SUMMARY_TOKEN_LIMIT)
            db.add(conversation)
            db.commit()

    return truncate_to_tokens(conversation.summary or "", _SUMMARY_TOKEN_LIMIT)


def _overflow_text(db: Session, conversation_id: str, kept_count: int) -> str:
    total = db.execute(
        select(func.count()).select_from(Message).where(Message.conversation_id == conversation_id)
    ).scalar_one()
    if not kept_count or total <= kept_count + _SUMMARY_TRIGGER_OVERFLOW:
        return ""

    # Only the turns that fell out of the window, oldest-first, capped so the
    # summarisation prompt itself stays small.
    older = (
        db.execute(
            select(Message)
            .where(Message.conversation_id == conversation_id)
            .order_by(Message.created_at)
            .limit(total - kept_count)
        )
        .scalars()
        .all()
    )
    return "\n".join(f"{m.role}: {m.content}" for m in older[-20:])[:6000]


def extract_facts(user_message: str, assistant_message: str) -> list[str]:
    """Pull durable facts from a turn. Uses the model when available."""
    if settings.generation_configured:
        raw = complete_text(
            _FACT_PROMPT.format(user=user_message[:2000], assistant=assistant_message[:2000]),
            max_tokens=200,
        )
        facts = [
            line.strip(" -•\t")
            for line in raw.splitlines()
            if 8 < len(line.strip(" -•\t")) < 240
        ]
        if facts:
            return facts[:_MAX_FACTS_PER_TURN]

    facts = []
    for sentence in (user_message or "").replace("\n", ".").split("."):
        cleaned = sentence.strip()
        if 8 < len(cleaned) < 240 and any(m in cleaned.lower() for m in _FACT_MARKERS):
            facts.append(cleaned)
    return facts[:_MAX_FACTS_PER_TURN]


def persist_long_term(db: Session, user_id: str, conversation_id: str, facts: list[str]) -> int:
    """Store facts, skipping ones already recorded verbatim for this user."""
    if not facts:
        return 0

    existing = set(
        db.execute(
            select(Memory.content).where(Memory.user_id == user_id).limit(500)
        ).scalars().all()
    )
    fresh = [f for f in facts if f not in existing]
    if not fresh:
        return 0

    try:
        embedded = embed_texts(fresh)
        vectors = embedded.vectors
        model = embedded.model
    except EmbeddingError:
        # A fact without a vector is still recallable by recency, so store it.
        log.warning("could not embed new memories; storing without vectors")
        vectors = [None] * len(fresh)
        model = ""

    for fact, vector in zip(fresh, vectors, strict=True):
        db.add(
            Memory(
                id=new_id(),
                user_id=user_id,
                conversation_id=conversation_id,
                kind="long_term",
                content=fact,
                importance=0.6,
                embedding=vector,
                embedding_model=model if vector is not None else "",
            )
        )
    return len(fresh)
