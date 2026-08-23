"""Hybrid retrieval: dense + keyword, fused with RRF, then cross-encoder rerank.

Two invariants this module enforces that the previous version did not:

1. **Tenancy.** Every query is filtered by `documents.user_id`. There is no code
   path that reads chunks the caller does not own.
2. **Vector comparability.** Dense search only considers chunks embedded by the
   *same model* as the query. Cosine distance between vectors from different
   models is meaningless; comparing them returns confident nonsense.
"""

from dataclasses import dataclass, field

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import settings
from app.core.logging import get_logger
from app.core.vectors import as_pgvector
from app.services.embeddings import EmbeddingError, current_model, embed_query
from app.services.hybrid import rrf_fuse
from app.services.rerank import rerank

log = get_logger(__name__)


@dataclass
class RetrievalOutcome:
    hits: list[dict] = field(default_factory=list)
    dense_count: int = 0
    sparse_count: int = 0
    rerank_model: str = ""
    embedding_model: str = ""
    degraded: bool = False
    error: str = ""

    @property
    def mean_score(self) -> float:
        """Mean rerank score of returned passages — the CRAG grading signal."""
        scores = [h.get("rerank_score") for h in self.hits if h.get("rerank_score") is not None]
        return sum(scores) / len(scores) if scores else 0.0


def _scope(user_id: str, conversation_id: str | None, document_ids: list[str] | None) -> tuple[str, dict]:
    """Build the shared WHERE clause. `user_id` is non-negotiable.

    `document_ids` must already be filtered to ids this user owns (see
    `app.api.deps.owned_document_ids`); the `user_id` predicate here is the
    backstop that makes a mistake there non-exploitable.
    """
    filters = ["d.user_id = :uid"]
    params: dict = {"uid": user_id}

    if document_ids:
        # Bound the list so a huge array cannot blow up the query plan.
        filters.append("c.document_id = ANY(:dids)")
        params["dids"] = list(document_ids[:50])
    elif conversation_id:
        # This chat's documents, plus the user's unscoped (library-wide) ones.
        filters.append("(d.conversation_id = :cid OR d.conversation_id IS NULL)")
        params["cid"] = conversation_id
    return " AND ".join(filters), params


def similarity_search(
    db: Session,
    query_vector: list[float],
    user_id: str,
    embedding_model: str,
    top_k: int | None = None,
    conversation_id: str | None = None,
    document_ids: list[str] | None = None,
) -> list[dict]:
    top_k = top_k or settings.retrieval_top_k
    where, params = _scope(user_id, conversation_id, document_ids)
    params.update({"q": as_pgvector(query_vector), "k": top_k, "emodel": embedding_model})

    sql = text(
        f"""
        SELECT c.id, c.document_id, c.content, c.chunk_index, c.metadata,
               c.embedding_model, d.filename,
               1 - (c.embedding <=> CAST(:q AS vector)) AS score
        FROM chunks c
        JOIN documents d ON d.id = c.document_id
        WHERE {where}
          AND c.embedding IS NOT NULL
          AND c.embedding_model = :emodel
        ORDER BY c.embedding <=> CAST(:q AS vector)
        LIMIT :k
        """
    )
    rows = []
    for row in db.execute(sql, params).mappings().all():
        item = dict(row)
        item["score"] = float(item["score"] or 0.0)
        item["source"] = "dense"
        rows.append(item)
    return rows


def keyword_search(
    db: Session,
    query: str,
    user_id: str,
    top_k: int | None = None,
    conversation_id: str | None = None,
    document_ids: list[str] | None = None,
) -> list[dict]:
    top_k = top_k or settings.retrieval_top_k
    where, params = _scope(user_id, conversation_id, document_ids)
    params.update({"qs": query, "k": top_k})

    # Matches against the stored generated tsvector column so the GIN index is
    # usable; computing to_tsvector() per row made this a sequential scan.
    sql = text(
        f"""
        SELECT c.id, c.document_id, c.content, c.chunk_index, c.metadata,
               c.embedding_model, d.filename,
               ts_rank_cd(c.content_tsv, websearch_to_tsquery('english', :qs)) AS score
        FROM chunks c
        JOIN documents d ON d.id = c.document_id
        WHERE {where}
          AND c.content_tsv @@ websearch_to_tsquery('english', :qs)
        ORDER BY score DESC
        LIMIT :k
        """
    )
    try:
        rows = []
        for row in db.execute(sql, params).mappings().all():
            item = dict(row)
            item["score"] = float(item["score"] or 0.0)
            item["source"] = "keyword"
            rows.append(item)
        return rows
    except Exception:
        # A malformed tsquery must not take the whole search down — dense results
        # alone are still useful. Logged so it does not stay invisible.
        log.warning("keyword search failed; continuing with dense only", exc_info=True)
        db.rollback()
        return []


def retrieve_and_rerank(
    db: Session,
    query: str,
    user_id: str,
    conversation_id: str | None = None,
    document_ids: list[str] | None = None,
    image_path: str | None = None,
    top_n: int | None = None,
) -> RetrievalOutcome:
    top_n = top_n or settings.rerank_top_n
    outcome = RetrievalOutcome(embedding_model=current_model())

    try:
        embedded = embed_query(query, image_path=image_path)
    except EmbeddingError as exc:
        # Dense search is impossible; keyword search alone still beats nothing.
        log.warning("query embedding failed; keyword-only retrieval", extra={"error": str(exc)})
        outcome.error = str(exc)
        outcome.degraded = True
        dense: list[dict] = []
    else:
        outcome.embedding_model = embedded.model
        outcome.degraded = embedded.degraded
        dense = similarity_search(
            db,
            embedded.vectors[0],
            user_id=user_id,
            embedding_model=embedded.model,
            conversation_id=conversation_id,
            document_ids=document_ids,
        )

    sparse = keyword_search(
        db,
        query,
        user_id=user_id,
        conversation_id=conversation_id,
        document_ids=document_ids,
    )
    outcome.dense_count = len(dense)
    outcome.sparse_count = len(sparse)

    rankings = [r for r in (dense, sparse) if r]
    if not rankings:
        return outcome
    fused = rrf_fuse(rankings)
    if not fused:
        return outcome

    ranked = rerank(query, [h["content"] for h in fused], top_n=top_n)
    outcome.rerank_model = ranked.model
    outcome.degraded = outcome.degraded or ranked.degraded

    hits: list[dict] = []
    for index, score in ranked.ranking:
        if 0 <= index < len(fused):
            item = dict(fused[index])
            item["rerank_score"] = float(score)
            hits.append(item)

    # Only fall back to fusion order if the reranker returned nothing usable.
    outcome.hits = hits or fused[:top_n]
    return outcome


def passages_from_hits(hits: list[dict]) -> list[dict]:
    passages = []
    for i, hit in enumerate(hits, start=1):
        passages.append(
            {
                "n": i,
                "chunk_id": hit.get("id"),
                "document_id": hit.get("document_id"),
                "filename": hit.get("filename"),
                "page": (hit.get("metadata") or {}).get("page"),
                "content": hit.get("content", ""),
                "score": float(
                    hit.get("rerank_score")
                    if hit.get("rerank_score") is not None
                    else hit.get("rrf_score") or hit.get("score") or 0.0
                ),
                "kind": "passage",
            }
        )
    return passages
