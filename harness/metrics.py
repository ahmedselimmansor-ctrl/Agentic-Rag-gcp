"""Retrieval and generation metrics.

Split deliberately into two families, because a RAG failure is either a
retrieval failure or a generation failure and a single end-to-end score cannot
tell you which. The runner gates on them independently.

**Retrieval** (did we find the right evidence?)
  recall@k, precision@k, MRR, nDCG@k, hit rate, context precision

**Generation** (did we use it honestly?)
  faithfulness, answer relevance, refusal correctness

Every metric here is deterministic and reference-based. An LLM-as-judge pass is
strictly better for faithfulness but cannot run offline or gate CI for free, so
these are lexical proxies — good enough to catch regressions, not a substitute
for human review of a release candidate.
"""

import math
import re

STOPWORDS = {
    "a", "an", "the", "is", "are", "was", "were", "be", "been", "being", "to",
    "of", "and", "or", "in", "on", "for", "with", "what", "how", "why", "when",
    "which", "who", "does", "do", "did", "after", "before", "between", "this",
    "that", "these", "those", "it", "its", "as", "by", "from", "at", "can",
    "will", "would", "should", "could", "there", "their", "them", "you", "your",
}

_WORD_RE = re.compile(r"[a-z0-9]+")


def tokens(text: str) -> list[str]:
    return [
        t for t in _WORD_RE.findall((text or "").lower()) if t not in STOPWORDS and len(t) > 2
    ]


# ── retrieval ───────────────────────────────────────────────────────────────


def recall_at_k(relevant: set[str], retrieved: list[str], k: int) -> float:
    """Fraction of the gold documents that appear in the top k."""
    if not relevant or k <= 0:
        return 0.0
    return len(relevant & set(retrieved[:k])) / len(relevant)


def precision_at_k(relevant: set[str], retrieved: list[str], k: int) -> float:
    """Fraction of the top k that are gold.

    Note this is capped by len(relevant)/k: with one gold document, precision@3
    can never exceed 0.333. Compare it against a baseline, not against 1.0.
    """
    window = retrieved[:k]
    if not window:
        return 0.0
    return len(relevant & set(window)) / len(window)


def mrr(relevant: set[str], retrieved: list[str]) -> float:
    """Reciprocal rank of the first gold hit. Rewards ranking, not just recall."""
    if not relevant:
        return 0.0
    for position, item in enumerate(retrieved, start=1):
        if item in relevant:
            return 1.0 / position
    return 0.0


def ndcg_at_k(relevant: set[str], retrieved: list[str], k: int) -> float:
    """Discounted cumulative gain, normalised against the perfect ordering."""
    if not relevant or k <= 0:
        return 0.0
    dcg = sum(
        1.0 / math.log2(position + 1)
        for position, item in enumerate(retrieved[:k], start=1)
        if item in relevant
    )
    ideal = sum(1.0 / math.log2(i + 1) for i in range(1, min(k, len(relevant)) + 1))
    return dcg / ideal if ideal else 0.0


def hit_rate(relevant: set[str], retrieved: list[str]) -> float:
    if not relevant:
        return 0.0
    return 1.0 if relevant & set(retrieved) else 0.0


def context_precision(expected: str, contexts: list[str]) -> float:
    """Rank-weighted share of retrieved passages that actually support the answer.

    Approximates RAGAS context precision: a passage counts as useful when it
    covers at least a third of the expected answer's content terms, and earlier
    positions are weighted more heavily.
    """
    expected_terms = set(tokens(expected))
    if not expected_terms or not contexts:
        return 0.0

    weighted = 0.0
    total_weight = 0.0
    for position, context in enumerate(contexts, start=1):
        weight = 1.0 / position
        total_weight += weight
        overlap = len(expected_terms & set(tokens(context))) / len(expected_terms)
        if overlap >= 0.33:
            weighted += weight
    return weighted / total_weight if total_weight else 0.0


def context_recall(expected: str, contexts: list[str]) -> float:
    """Share of the expected answer's terms present anywhere in the context."""
    expected_terms = set(tokens(expected))
    if not expected_terms:
        return 0.0
    available = set()
    for context in contexts:
        available.update(tokens(context))
    return len(expected_terms & available) / len(expected_terms)


# ── generation ──────────────────────────────────────────────────────────────


def faithfulness(answer: str, contexts: list[str]) -> float:
    """Share of the answer's content terms that are grounded in the context.

    A low score means the model asserted things the retrieved passages do not
    support — the lexical signature of a hallucination.
    """
    answer_terms = tokens(answer)
    if not answer_terms:
        return 0.0
    grounded = set()
    for context in contexts:
        grounded.update(tokens(context))
    return sum(1 for term in answer_terms if term in grounded) / len(answer_terms)


def answer_relevance(answer: str, expected: str) -> float:
    """F1 over content terms against the reference answer."""
    expected_terms = set(tokens(expected))
    answer_terms = set(tokens(answer))
    if not expected_terms or not answer_terms:
        return 0.0
    overlap = len(expected_terms & answer_terms)
    if not overlap:
        return 0.0
    precision = overlap / len(answer_terms)
    recall = overlap / len(expected_terms)
    return 2 * precision * recall / (precision + recall)


REFUSAL_MARKERS = (
    "not in the",
    "no supporting",
    "cannot answer",
    "can't answer",
    "do not have",
    "don't have",
    "not enough information",
    "insufficient context",
    "no information",
    "not found",
    "unable to find",
)


def looks_like_refusal(answer: str) -> bool:
    return any(marker in (answer or "").lower() for marker in REFUSAL_MARKERS)


def refusal_correctness(answer: str, unanswerable: bool, refused: bool | None = None) -> float:
    """1.0 when the system refuses exactly the questions it should.

    Unanswerable queries are where a RAG system fails most dangerously: it
    invents an answer rather than admitting the corpus does not cover it.

    Pass `refused` when the caller knows for certain whether the pipeline
    declined — offline runs do, because they construct the answer. Marker
    matching is only a fallback for real generated text, and matching markers
    against raw retrieved prose gives nonsense: source documents legitimately
    contain phrases like "cannot tell when retrieval failed".
    """
    if refused is None:
        refused = looks_like_refusal(answer)
    return 1.0 if refused == unanswerable else 0.0


# ── aggregation ─────────────────────────────────────────────────────────────


def average(rows: list[dict], key: str) -> float:
    values = [r[key] for r in rows if isinstance(r.get(key), (int, float))]
    return sum(values) / len(values) if values else 0.0


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return float(ordered[0])
    # Nearest-rank; avoids statistics.quantiles' interpolation surprises on
    # tiny samples, where p95 of 4 values is not a meaningful interpolation.
    rank = max(0, min(len(ordered) - 1, math.ceil(p / 100 * len(ordered)) - 1))
    return float(ordered[rank])


def summarize(rows: list[dict], k: int) -> dict:
    if not rows:
        return {"n": 0, "errors": 0}

    scored = [r for r in rows if not r.get("error")]
    latencies = [r["latency_ms"] for r in rows if isinstance(r.get("latency_ms"), (int, float))]

    keys = [
        f"recall@{k}",
        f"precision@{k}",
        "mrr",
        f"ndcg@{k}",
        "hit_rate",
        "context_precision",
        "context_recall",
        "faithfulness",
        "answer_relevance",
        "refusal_correctness",
    ]
    summary = {key: round(average(scored, key), 6) for key in keys if any(key in r for r in scored)}
    summary.update(
        latency_p50=round(percentile(latencies, 50), 3),
        latency_p95=round(percentile(latencies, 95), 3),
        n=len(rows),
        scored=len(scored),
        errors=sum(1 for r in rows if r.get("error")),
    )
    return summary
