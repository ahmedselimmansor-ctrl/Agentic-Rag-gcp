"""Web search: Tavily when configured, DuckDuckGo otherwise.

Results are untrusted third-party text that ends up inside a model prompt, so
snippets are length-capped and stripped of control characters before they get
anywhere near the context window.
"""

import re

import httpx

from app.config import settings
from app.core.logging import get_logger

log = get_logger(__name__)

MAX_SNIPPET_CHARS = 1200
MAX_TITLE_CHARS = 300
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


class WebSearchError(RuntimeError):
    pass


def _clean(value: str, limit: int) -> str:
    return _CONTROL_CHARS.sub("", (value or "").strip())[:limit]


def _normalize(title: str, url: str, snippet: str) -> dict:
    return {
        "title": _clean(title, MAX_TITLE_CHARS),
        "url": _clean(url, 2000),
        "snippet": _clean(snippet, MAX_SNIPPET_CHARS),
    }


def web_search(query: str, max_results: int = 5) -> list[dict]:
    query = (query or "").strip()[:500]
    if not query:
        return []

    if settings.tavily_api_key:
        try:
            return _tavily(query, max_results)
        except Exception as exc:
            log.warning("tavily search failed; trying duckduckgo", extra={"error": str(exc)[:300]})

    try:
        return _duckduckgo(query, max_results)
    except Exception as exc:
        raise WebSearchError(str(exc)[:300]) from exc


def _tavily(query: str, max_results: int) -> list[dict]:
    with httpx.Client(timeout=settings.web_search_timeout_seconds) as client:
        response = client.post(
            "https://api.tavily.com/search",
            # Tavily accepts the key in the body, but sending it as a bearer token
            # keeps it out of any proxy that logs request payloads.
            headers={"Authorization": f"Bearer {settings.tavily_api_key}"},
            json={"query": query, "max_results": max_results},
        )
        response.raise_for_status()
        data = response.json()
    return [
        _normalize(r.get("title", ""), r.get("url", ""), r.get("content", ""))
        for r in (data.get("results") or [])[:max_results]
    ]


def _duckduckgo(query: str, max_results: int) -> list[dict]:
    try:
        from ddgs import DDGS
    except ImportError:  # older package name
        from duckduckgo_search import DDGS  # type: ignore[no-redef]

    results = []
    with DDGS(timeout=int(settings.web_search_timeout_seconds)) as ddgs:
        for row in ddgs.text(query, max_results=max_results):
            results.append(
                _normalize(
                    row.get("title", ""),
                    row.get("href") or row.get("url", ""),
                    row.get("body") or row.get("snippet", ""),
                )
            )
    return results
