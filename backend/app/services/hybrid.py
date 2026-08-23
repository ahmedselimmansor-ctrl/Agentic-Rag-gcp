"""Reciprocal rank fusion.

RRF combines rankings by position rather than score, which is exactly what we
want here: a cosine similarity and a `ts_rank_cd` value live on different scales
and are not comparable, but their ranks are.

    score(d) = sum over rankings of  weight / (k + rank(d))

`k` (60 by convention) damps the influence of the very top positions so one
ranker cannot dominate the fusion outright.
"""


def rrf_fuse(
    rankings: list[list[dict]], k: int = 60, weights: list[float] | None = None
) -> list[dict]:
    if not rankings:
        return []
    if weights is None:
        weights = [1.0] * len(rankings)
    if len(weights) != len(rankings):
        raise ValueError("weights must be the same length as rankings")

    scores: dict[str, float] = {}
    items: dict[str, dict] = {}
    contributors: dict[str, set[str]] = {}

    for ranking, weight in zip(rankings, weights, strict=True):
        for rank, item in enumerate(ranking):
            key = item.get("id") or item.get("chunk_id")
            if key is None:
                # No stable identity: fall back to content so two copies of the
                # same passage from different rankers still fuse instead of
                # colliding on a positional key, which is what `rank` did before.
                key = f"content:{hash(item.get('content', ''))}"
            key = str(key)
            scores[key] = scores.get(key, 0.0) + weight / (k + rank + 1)
            items.setdefault(key, item)
            contributors.setdefault(key, set()).add(item.get("source", "unknown"))

    fused = []
    for key, score in sorted(scores.items(), key=lambda kv: kv[1], reverse=True):
        row = dict(items[key])
        row["rrf_score"] = score
        # Appearing in both rankings is a useful confidence signal downstream.
        row["matched_by"] = sorted(contributors[key])
        fused.append(row)
    return fused
