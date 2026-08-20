import httpx

from app.config import settings


def web_search(query: str, max_results: int = 5) -> list[dict]:
    if settings.tavily_api_key:
        try:
            return _tavily(query, max_results)
        except Exception:
            pass
    return _ddg(query, max_results)


def _tavily(query: str, max_results: int) -> list[dict]:
    with httpx.Client(timeout=20) as client:
        res = client.post(
            "https://api.tavily.com/search",
            json={"api_key": settings.tavily_api_key, "query": query, "max_results": max_results},
        )
        res.raise_for_status()
        data = res.json()
    return [
        {"title": r.get("title", ""), "url": r.get("url", ""), "snippet": r.get("content", "")}
        for r in data.get("results", [])
    ]


def _ddg(query: str, max_results: int) -> list[dict]:
    try:
        from ddgs import DDGS
    except ImportError:
        from duckduckgo_search import DDGS  # type: ignore

    results = []
    with DDGS() as ddgs:
        for r in ddgs.text(query, max_results=max_results):
            results.append(
                {
                    "title": r.get("title", ""),
                    "url": r.get("href") or r.get("url", ""),
                    "snippet": r.get("body") or r.get("snippet", ""),
                }
            )
    return results
