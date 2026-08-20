from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import settings
from app.core.vectors import as_pgvector
from app.services.embeddings import embed_query
from app.services.hybrid import rrf_fuse
from app.services.rerank import rerank


def _scope(conversation_id: str | None, document_ids: list[str] | None) -> tuple[str, dict]:
    filters = ["c.embedding IS NOT NULL"]
    params: dict = {}
    if document_ids:
        clean = [d for d in document_ids if d and all(ch.isalnum() or ch in "-_" for ch in d)]
        if clean:
            filters.append("c.document_id = ANY(CAST(:dids AS text[]))")
            params["dids"] = "{" + ",".join(clean) + "}"
    elif conversation_id:
        filters.append("(d.conversation_id = :cid OR d.conversation_id IS NULL)")
        params["cid"] = conversation_id
    return " AND ".join(filters), params


def similarity_search(
    db: Session,
    query_vector: list[float],
    top_k: int | None = None,
    conversation_id: str | None = None,
    document_ids: list[str] | None = None,
) -> list[dict]:
    top_k = top_k or settings.retrieval_top_k
    where, params = _scope(conversation_id, document_ids)
    params.update({"q": as_pgvector(query_vector), "k": top_k})
    sql = text(
        f"""
        SELECT c.id, c.document_id, c.content, c.chunk_index, c.metadata,
               d.filename,
               1 - (c.embedding <=> CAST(:q AS vector)) AS score
        FROM chunks c
        JOIN documents d ON d.id = c.document_id
        WHERE {where}
        ORDER BY c.embedding <=> CAST(:q AS vector)
        LIMIT :k
        """
    )
    rows = []
    for r in db.execute(sql, params).mappings().all():
        item = dict(r)
        item["score"] = float(item["score"] or 0)
        rows.append(item)
    return rows


def keyword_search(
    db: Session,
    query: str,
    top_k: int | None = None,
    conversation_id: str | None = None,
    document_ids: list[str] | None = None,
) -> list[dict]:
    top_k = top_k or settings.retrieval_top_k
    where, params = _scope(conversation_id, document_ids)
    where = where.replace("c.embedding IS NOT NULL", "length(c.content) > 0")
    params.update({"qs": query, "k": top_k})
    sql = text(
        f"""
        SELECT c.id, c.document_id, c.content, c.chunk_index, c.metadata,
               d.filename,
               ts_rank_cd(to_tsvector('english', c.content), plainto_tsquery('english', :qs)) AS score
        FROM chunks c
        JOIN documents d ON d.id = c.document_id
        WHERE {where}
          AND to_tsvector('english', c.content) @@ plainto_tsquery('english', :qs)
        ORDER BY score DESC
        LIMIT :k
        """
    )
    try:
        with db.begin_nested():
            rows = []
            for r in db.execute(sql, params).mappings().all():
                item = dict(r)
                item["score"] = float(item["score"] or 0)
                rows.append(item)
            return rows
    except Exception:
        return []


def retrieve_and_rerank(
    db: Session,
    query: str,
    conversation_id: str | None = None,
    document_ids: list[str] | None = None,
    image_path: str | None = None,
) -> list[dict]:
    vector = embed_query(query, image_path=image_path)
    dense = similarity_search(
        db,
        vector,
        conversation_id=conversation_id,
        document_ids=document_ids or None,
    )
    sparse = keyword_search(
        db,
        query,
        conversation_id=conversation_id,
        document_ids=document_ids or None,
    )
    hits = rrf_fuse([dense, sparse]) if sparse else dense
    if not hits:
        return []
    ranked = rerank(query, [h["content"] for h in hits])
    out = []
    for idx, score in ranked:
        if 0 <= idx < len(hits):
            item = dict(hits[idx])
            item["rerank_score"] = score
            out.append(item)
    return out or hits[: settings.rerank_top_n]


def passages_from_hits(hits: list[dict]) -> list[dict]:
    passages = []
    for i, h in enumerate(hits, start=1):
        passages.append(
            {
                "n": i,
                "chunk_id": h.get("id"),
                "document_id": h.get("document_id"),
                "filename": h.get("filename"),
                "content": h.get("content", ""),
                "score": float(h.get("rerank_score") or h.get("rrf_score") or h.get("score") or 0),
                "kind": "passage",
            }
        )
    return passages
