from fastapi import APIRouter, HTTPException, status

from app.api.deps import DbSession, SearchUser, owned_document_ids
from app.core.logging import get_logger
from app.schemas.chat import SearchRequest
from app.services.embeddings import EmbeddingError, embed_query
from app.services.retrieval import (
    keyword_search,
    passages_from_hits,
    retrieve_and_rerank,
    similarity_search,
)

log = get_logger(__name__)

router = APIRouter(prefix="/api/search", tags=["search"])


@router.post("")
def search(body: SearchRequest, db: DbSession, user: SearchUser):
    """Full hybrid retrieval: dense + keyword, RRF fused, then reranked."""
    outcome = retrieve_and_rerank(
        db,
        body.query,
        user_id=user.id,
        conversation_id=body.conversation_id,
        document_ids=owned_document_ids(db, body.document_ids, user) or None,
        top_n=body.top_k,
    )
    return {
        "query": body.query,
        "passages": passages_from_hits(outcome.hits[: body.top_k]),
        "diagnostics": {
            "dense_hits": outcome.dense_count,
            "keyword_hits": outcome.sparse_count,
            "embedding_model": outcome.embedding_model,
            "rerank_model": outcome.rerank_model,
            "mean_score": round(outcome.mean_score, 6),
            "degraded": outcome.degraded,
            "error": outcome.error,
        },
    }


@router.post("/similar")
def similar(body: SearchRequest, db: DbSession, user: SearchUser):
    """Dense-only nearest neighbours. Useful for debugging embedding quality."""
    try:
        embedded = embed_query(body.query)
    except EmbeddingError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc

    hits = similarity_search(
        db,
        embedded.vectors[0],
        user_id=user.id,
        embedding_model=embedded.model,
        top_k=body.top_k,
        conversation_id=body.conversation_id,
        document_ids=owned_document_ids(db, body.document_ids, user) or None,
    )
    return {
        "query": body.query,
        "embedding_model": embedded.model,
        "degraded": embedded.degraded,
        "hits": passages_from_hits(hits),
    }


@router.post("/keyword")
def keyword(body: SearchRequest, db: DbSession, user: SearchUser):
    """Postgres full-text search only."""
    hits = keyword_search(
        db,
        body.query,
        user_id=user.id,
        top_k=body.top_k,
        conversation_id=body.conversation_id,
        document_ids=owned_document_ids(db, body.document_ids, user) or None,
    )
    return {"query": body.query, "hits": passages_from_hits(hits)}
