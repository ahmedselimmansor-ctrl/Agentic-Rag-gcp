import httpx

from app.config import settings


def rerank(query: str, documents: list[str], top_n: int | None = None) -> list[tuple[int, float]]:
    top_n = top_n or settings.rerank_top_n
    if not documents:
        return []
    if not settings.dashscope_api_key:
        return [(i, 1.0 - i * 0.01) for i in range(min(top_n, len(documents)))]

    url = f"{settings.dashscope_base_url.rstrip('/')}/services/rerank/text-rerank/text-rerank"
    payload = {
        "model": settings.rerank_model,
        "input": {"query": query, "documents": documents},
        "parameters": {"top_n": top_n, "return_documents": False},
    }
    headers = {
        "Authorization": f"Bearer {settings.dashscope_api_key}",
        "Content-Type": "application/json",
    }
    try:
        with httpx.Client(timeout=45) as client:
            res = client.post(url, json=payload, headers=headers)
            data = res.json()
    except Exception:
        return [(i, 1.0 - i * 0.01) for i in range(min(top_n, len(documents)))]
    results = (
        data.get("output", {}).get("results")
        or data.get("output", {}).get("scores")
        or []
    )
    ranked: list[tuple[int, float]] = []
    for item in results:
        idx = item.get("index", item.get("document_index", 0))
        score = float(item.get("relevance_score", item.get("score", 0.0)))
        ranked.append((idx, score))
    if not ranked:
        return [(i, 1.0 - i * 0.01) for i in range(min(top_n, len(documents)))]
    ranked.sort(key=lambda x: x[1], reverse=True)
    return ranked[:top_n]
