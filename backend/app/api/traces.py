from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.models.trace import Trace

router = APIRouter(prefix="/api/traces", tags=["traces"])


@router.get("")
def list_traces(limit: int = 50, db: Session = Depends(get_db)):
    rows = db.execute(select(Trace).order_by(Trace.created_at.desc()).limit(limit)).scalars().all()
    return [
        {
            "id": r.id,
            "conversation_id": r.conversation_id,
            "query": r.query,
            "answer": r.answer,
            "latency_ms": r.latency_ms,
            "score": r.score,
            "created_at": r.created_at,
        }
        for r in rows
    ]
