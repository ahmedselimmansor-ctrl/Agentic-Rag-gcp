"""Offline mirror of the production retrieval pipeline.

The point of the harness is to catch regressions in *our* code, so this uses the
real implementations wherever it can:

| Stage      | Production                     | Harness                          |
| ---------- | ------------------------------ | -------------------------------- |
| chunking   | `app.services.chunking`        | same code                        |
| embedding  | DashScope, or offline fallback | `offline_embed` (deterministic)  |
| dense      | pgvector `<=>` + HNSW          | exact NumPy cosine               |
| keyword    | Postgres `ts_rank_cd` + GIN    | BM25                             |
| fusion     | `app.services.hybrid.rrf_fuse` | same code                        |
| rerank     | qwen3-rerank, or lexical       | `rerank` lexical fallback        |

Only the two Postgres operators are substituted, and both are replaced with an
*exact* equivalent — HNSW is an approximation of exact cosine, so offline recall
is an upper bound on production recall. A regression here is always a real
regression in chunking, fusion or ranking.
"""

import math
import re
import time
from collections import Counter
from dataclasses import dataclass, field

import numpy as np

from app.services.chunking import chunk_text
from app.services.embeddings import offline_embed
from app.services.hybrid import rrf_fuse
from app.services.rerank import rerank

_WORD_RE = re.compile(r"[a-z0-9]+")

# Okapi BM25 defaults.
_BM25_K1 = 1.5
_BM25_B = 0.75


def tokenize(text: str) -> list[str]:
    return _WORD_RE.findall((text or "").lower())


@dataclass
class Chunk:
    chunk_id: str
    doc_id: str
    title: str
    content: str


@dataclass
class Index:
    chunks: list[Chunk] = field(default_factory=list)
    vectors: np.ndarray | None = None
    # BM25 state
    doc_terms: list[Counter] = field(default_factory=list)
    doc_lengths: list[int] = field(default_factory=list)
    avg_length: float = 0.0
    inverse_df: dict[str, float] = field(default_factory=dict)

    def __len__(self) -> int:
        return len(self.chunks)


def build_index(corpus: list[dict], max_tokens: int = 120, overlap_tokens: int = 24) -> Index:
    """Chunk the corpus with the production chunker and index the result."""
    index = Index()
    for document in corpus:
        pieces = chunk_text(document["text"], max_tokens=max_tokens, overlap_tokens=overlap_tokens)
        for i, piece in enumerate(pieces):
            index.chunks.append(
                Chunk(
                    chunk_id=f"{document['doc_id']}#{i}",
                    doc_id=document["doc_id"],
                    title=document.get("title", ""),
                    content=piece,
                )
            )
    if not index.chunks:
        return index

    index.vectors = np.array([offline_embed(c.content) for c in index.chunks], dtype=np.float64)

    total = len(index.chunks)
    document_frequency: Counter = Counter()
    for chunk in index.chunks:
        terms = Counter(tokenize(chunk.content))
        index.doc_terms.append(terms)
        index.doc_lengths.append(sum(terms.values()))
        document_frequency.update(terms.keys())

    index.avg_length = sum(index.doc_lengths) / total
    index.inverse_df = {
        term: math.log(1 + (total - count + 0.5) / (count + 0.5))
        for term, count in document_frequency.items()
    }
    return index


def dense_search(index: Index, query: str, top_k: int) -> list[dict]:
    if index.vectors is None or not len(index):
        return []
    # Vectors are L2-normalised, so a dot product is the cosine similarity.
    query_vector = np.array(offline_embed(query), dtype=np.float64)
    scores = index.vectors @ query_vector
    order = np.argsort(-scores)[:top_k]
    return [
        {
            "id": index.chunks[i].chunk_id,
            "doc_id": index.chunks[i].doc_id,
            "content": index.chunks[i].content,
            "score": float(scores[i]),
            "source": "dense",
        }
        for i in order
        if scores[i] > 0
    ]


def keyword_search(index: Index, query: str, top_k: int) -> list[dict]:
    terms = tokenize(query)
    if not terms or not len(index):
        return []

    scored: list[tuple[int, float]] = []
    for i, doc in enumerate(index.doc_terms):
        length = index.doc_lengths[i] or 1
        score = 0.0
        for term in terms:
            frequency = doc.get(term, 0)
            if not frequency:
                continue
            idf = index.inverse_df.get(term, 0.0)
            denominator = frequency + _BM25_K1 * (
                1 - _BM25_B + _BM25_B * length / index.avg_length
            )
            score += idf * (frequency * (_BM25_K1 + 1)) / denominator
        if score > 0:
            scored.append((i, score))

    scored.sort(key=lambda x: x[1], reverse=True)
    return [
        {
            "id": index.chunks[i].chunk_id,
            "doc_id": index.chunks[i].doc_id,
            "content": index.chunks[i].content,
            "score": score,
            "source": "keyword",
        }
        for i, score in scored[:top_k]
    ]


@dataclass
class PipelineResult:
    passages: list[dict]
    latency_ms: float
    dense_count: int
    keyword_count: int

    @property
    def doc_ids(self) -> list[str]:
        """Retrieved document ids, deduplicated, in rank order."""
        seen: set[str] = set()
        ordered = []
        for passage in self.passages:
            if passage["doc_id"] not in seen:
                seen.add(passage["doc_id"])
                ordered.append(passage["doc_id"])
        return ordered

    @property
    def contexts(self) -> list[str]:
        return [p["content"] for p in self.passages]


def retrieve(index: Index, query: str, top_k: int = 20, top_n: int = 6) -> PipelineResult:
    """Full hybrid retrieval, mirroring `app.services.retrieval.retrieve_and_rerank`."""
    started = time.perf_counter()

    dense = dense_search(index, query, top_k)
    keyword = keyword_search(index, query, top_k)
    rankings = [r for r in (dense, keyword) if r]
    if not rankings:
        return PipelineResult([], (time.perf_counter() - started) * 1000, 0, 0)

    fused = rrf_fuse(rankings)
    ranked = rerank(query, [hit["content"] for hit in fused], top_n=top_n)

    passages = []
    for position, (chunk_index, score) in enumerate(ranked.ranking, start=1):
        if 0 <= chunk_index < len(fused):
            passage = dict(fused[chunk_index])
            passage["rerank_score"] = score
            passage["n"] = position
            passages.append(passage)

    return PipelineResult(
        passages=passages or fused[:top_n],
        latency_ms=(time.perf_counter() - started) * 1000,
        dense_count=len(dense),
        keyword_count=len(keyword),
    )
