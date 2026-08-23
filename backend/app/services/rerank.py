"""Cross-encoder reranking via DashScope, with an honest offline fallback.

Reranking is a *precision* step: it reorders an already-retrieved candidate list.
Unlike embeddings, a failure here degrades ranking rather than corrupting stored
data, so falling back is acceptable — but the caller is always told, because a
fallback score must never be mistaken for a model relevance score when grading
retrieval quality (CRAG) or reporting eval metrics.
"""

import random
import time
from dataclasses import dataclass

import httpx

from app.config import settings
from app.core.logging import get_logger

log = get_logger(__name__)

_RETRYABLE_STATUS = {408, 425, 429, 500, 502, 503, 504}


@dataclass(frozen=True)
class RerankResult:
    # (index into the input documents, relevance score in [0,1])
    ranking: list[tuple[int, float]]
    model: str
    degraded: bool


# Function words carry no relevance signal. Counting them let a passage share
# "the/is/of/in" with a query about something entirely absent from the corpus
# and still score above the CRAG grading threshold — so the agent answered
# instead of admitting it had nothing.
_STOPWORDS = frozenset(
    """a an the is are was were be been being to of and or in on for with what how
    why when which who does do did after before between this that these those it its
    as by from at can will would should could there their them you your i me my we
    our us he she they his her not no if then than so such about into over under
    """.split()
)

# Terms longer than this are compared on a prefix, so "operator"/"operators" and
# "postgres"/"postgresql" match. Cheap stand-in for stemming; the real
# cross-encoder handles morphology natively.
_STEM_PREFIX = 5


def _content_terms(text: str) -> set[str]:
    from app.services.embeddings import _WORD_RE  # shared tokenisation

    terms = set()
    for word in _WORD_RE.findall((text or "").lower()):
        if word in _STOPWORDS or len(word) < 3:
            continue
        terms.add(word[:_STEM_PREFIX] if len(word) > _STEM_PREFIX else word)
    return terms


def _lexical_scores(query: str, documents: list[str]) -> list[tuple[int, float]]:
    """Offline fallback: stopword-filtered, stem-tolerant term overlap.

    Weak but *meaningful*. The original fallback returned `1.0 - i * 0.01`,
    which preserved input order while looking like a confidence score — so the
    grader could never distinguish a good match from a bad one.
    """
    q_terms = _content_terms(query)
    if not q_terms:
        return [(i, 0.0) for i in range(len(documents))]

    scored: list[tuple[int, float]] = []
    for i, doc in enumerate(documents):
        d_terms = _content_terms(doc)
        if not d_terms:
            scored.append((i, 0.0))
            continue
        overlap = len(q_terms & d_terms)
        # Coverage is what matters for relevance; density mildly favours a
        # focused passage over a long one that mentions the terms in passing.
        coverage = overlap / len(q_terms)
        density = overlap / min(len(d_terms), 120)
        scored.append((i, round(0.8 * coverage + 0.2 * density, 6)))
    scored.sort(key=lambda x: x[1], reverse=True)
    return scored


def _endpoint() -> str:
    return f"{settings.resolved_dashscope_base_url}/services/rerank/text-rerank/text-rerank"


def _post_with_retry(payload: dict) -> dict | None:
    headers = {
        "Authorization": f"Bearer {settings.dashscope_api_key}",
        "Content-Type": "application/json",
    }
    attempts = max(1, settings.dashscope_max_retries)
    last_error = "unknown error"

    for attempt in range(attempts):
        try:
            with httpx.Client(timeout=settings.dashscope_timeout_seconds) as client:
                response = client.post(_endpoint(), json=payload, headers=headers)
        except httpx.RequestError as exc:
            last_error = f"transport error: {exc}"
        else:
            if response.status_code < 400:
                try:
                    return response.json()
                except ValueError as exc:
                    last_error = f"invalid JSON: {exc}"
                    break
            last_error = f"HTTP {response.status_code}: {response.text[:300]}"
            if response.status_code not in _RETRYABLE_STATUS:
                break

        if attempt < attempts - 1:
            time.sleep((2**attempt) * 0.4 + random.uniform(0, 0.2))

    log.warning("rerank failed, falling back to lexical ordering", extra={"error": last_error})
    return None


def _parse(data: dict, document_count: int) -> list[tuple[int, float]]:
    output = data.get("output") or {}
    results = output.get("results") or output.get("scores") or []
    ranking: list[tuple[int, float]] = []
    for item in results:
        if not isinstance(item, dict):
            continue
        try:
            index = int(item.get("index", item.get("document_index")))
            score = float(item.get("relevance_score", item.get("score", 0.0)))
        except (TypeError, ValueError):
            continue
        # Guard against an out-of-range index silently selecting the wrong passage.
        if 0 <= index < document_count:
            ranking.append((index, score))
    ranking.sort(key=lambda x: x[1], reverse=True)
    return ranking


def rerank(query: str, documents: list[str], top_n: int | None = None) -> RerankResult:
    top_n = top_n or settings.rerank_top_n
    if not documents:
        return RerankResult([], "none", False)

    # Enforce the documented API ceilings before calling rather than eating a 400.
    capped = documents[: settings.rerank_max_documents]
    truncated = [(d or "")[: settings.rerank_max_document_chars] for d in capped]
    if len(documents) > len(capped):
        log.info(
            "rerank candidate list truncated to API limit",
            extra={"received": len(documents), "sent": len(capped)},
        )

    if not settings.embeddings_configured:
        return RerankResult(_lexical_scores(query, truncated)[:top_n], "lexical-overlap", True)

    data = _post_with_retry(
        {
            "model": settings.rerank_model,
            "input": {"query": query[:4000], "documents": truncated},
            "parameters": {"top_n": min(top_n, len(truncated)), "return_documents": False},
        }
    )
    if data is None:
        return RerankResult(_lexical_scores(query, truncated)[:top_n], "lexical-overlap", True)

    ranking = _parse(data, len(truncated))
    if not ranking:
        log.warning("rerank returned no usable results; using lexical ordering")
        return RerankResult(_lexical_scores(query, truncated)[:top_n], "lexical-overlap", True)
    return RerankResult(ranking[:top_n], settings.rerank_model, False)
