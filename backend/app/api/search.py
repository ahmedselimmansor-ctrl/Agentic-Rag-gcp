from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.schemas.chat import SearchRequest
from app.services.retrieval import keyword_search, passages_from_hits, retrieve_and_rerank, similarity_search
from app.services.embeddings import embed_query

router = APIRouter(prefix="/api/search", tags=["search"])


@router.post("")
def search(body: SearchRequest, db: Session = Depends(get_db)):
    try:
        hits = retrieve_and_rerank(db, body.query, conversation_id=body.conversation_id)
    except Exception as exc:
        raise HTTPException(502, f"search failed: {exc}") from exc
    return {"query": body.query, "passages": passages_from_hits(hits[: body.top_k])}


@router.post("/similar")
def similar(body: SearchRequest, db: Session = Depends(get_db)):
    vector = embed_query(body.query)
    hits = similarity_search(db, vector, top_k=body.top_k, conversation_id=body.conversation_id)
    return {"query": body.query, "hits": hits}


@router.post("/keyword")
def keyword(body: SearchRequest, db: Session = Depends(get_db)):
    hits = keyword_search(db, body.query, top_k=body.top_k, conversation_id=body.conversation_id)
    return {"query": body.query, "hits": hits}
