import math
import statistics


STOP = {
    "a", "an", "the", "is", "are", "was", "were", "be", "to", "of", "and", "or",
    "in", "on", "for", "with", "what", "how", "why", "does", "do", "after",
    "between", "this", "that", "it", "as", "by", "from", "at",
}


def tokens(text: str) -> list[str]:
    return [t for t in "".join(ch.lower() if ch.isalnum() else " " for ch in (text or "")).split() if t not in STOP and len(t) > 2]


def recall_at_k(relevant: set[str], retrieved: list[str], k: int) -> float:
    if not relevant or k <= 0:
        return 0.0
    return len(relevant.intersection(retrieved[:k])) / len(relevant)


def precision_at_k(relevant: set[str], retrieved: list[str], k: int) -> float:
    if k <= 0:
        return 0.0
    chunk = retrieved[:k]
    if not chunk:
        return 0.0
    return len(relevant.intersection(chunk)) / len(chunk)


def mrr(relevant: set[str], retrieved: list[str]) -> float:
    if not relevant:
        return 0.0
    for i, item in enumerate(retrieved, start=1):
        if item in relevant:
            return 1.0 / i
    return 0.0


def ndcg_at_k(relevant: set[str], retrieved: list[str], k: int) -> float:
    if not relevant or k <= 0:
        return 0.0
    dcg = 0.0
    for i, item in enumerate(retrieved[:k], start=1):
        if item in relevant:
            dcg += 1.0 / math.log2(i + 1)
    ideal = sum(1.0 / math.log2(i + 1) for i in range(1, min(k, len(relevant)) + 1))
    return dcg / ideal if ideal else 0.0


def hit_rate(relevant: set[str], retrieved: list[str]) -> float:
    if not relevant:
        return 0.0
    return 1.0 if relevant.intersection(retrieved) else 0.0


def faithfulness_heuristic(answer: str, passages: list[str]) -> float:
    if not answer.strip():
        return 0.0
    blob = " ".join(tokens(" ".join(passages)))
    words = tokens(answer)
    if not words:
        return 1.0
    return sum(1 for t in words if t in blob) / len(words)


def answer_overlap(answer: str, expected: str) -> float:
    exp = set(tokens(expected))
    got = set(tokens(answer))
    if not exp:
        return 0.0
    return len(exp.intersection(got)) / len(exp)


def average(rows: list[dict], key: str) -> float:
    vals = [r[key] for r in rows if isinstance(r.get(key), (int, float))]
    return sum(vals) / len(vals) if vals else 0.0


def percentile(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    if len(vals) == 1:
        return float(vals[0])
    return float(statistics.quantiles(vals, n=100, method="inclusive")[min(99, max(0, int(p) - 1))])
