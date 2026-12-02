"""Web search through a SearXNG-compatible JSON endpoint.

The platform deliberately does not hard-code a search vendor. Set
``APP_SEARCH_URL`` to an endpoint that accepts ``q``/``format=json`` and returns
``{"results": [{"title", "url", "content"}]}``; responses with a ``snippet``
field (Tavily-style) are accepted as well.
"""

from __future__ import annotations

from typing import Any

import httpx

from app.core.config import get_settings
from app.core.contracts import ToolContext
from app.core.exceptions import ToolError

_MAX_TITLE_CHARS = 300
_MAX_SNIPPET_CHARS = 500
_HARD_MAX_RESULTS = 10


async def web_search_tool(
    arguments: dict[str, Any], ctx: ToolContext
) -> dict[str, Any]:
    query = str(arguments.get("query") or "").strip()
    if not query:
        raise ToolError("query is required")

    settings = get_settings()
    endpoint = settings.search_url.strip()
    if not endpoint:
        raise ToolError(
            "Web search is not configured; set APP_SEARCH_URL to a "
            "SearXNG-compatible JSON endpoint"
        )

    try:
        max_results = int(arguments.get("max_results") or settings.search_max_results)
    except (TypeError, ValueError) as exc:
        raise ToolError("max_results must be an integer") from exc
    max_results = max(1, min(_HARD_MAX_RESULTS, max_results))

    headers: dict[str, str] = {}
    if settings.search_api_key:
        headers["Authorization"] = f"Bearer {settings.search_api_key}"

    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(settings.search_timeout_seconds, connect=5.0)
        ) as client:
            response = await client.get(
                endpoint,
                params={"q": query, "format": "json"},
                headers=headers,
            )
    except httpx.HTTPError as exc:
        raise ToolError(f"Search request failed: {exc}") from exc

    if response.status_code >= 400:
        raise ToolError(
            f"Search provider returned {response.status_code}: {response.text[:200]}"
        )
    try:
        payload = response.json()
    except ValueError as exc:
        raise ToolError("Search provider returned a non-JSON response") from exc
    raw_results = payload.get("results") if isinstance(payload, dict) else None
    if not isinstance(raw_results, list):
        raise ToolError("Search provider returned an unexpected payload")

    results: list[dict[str, str]] = []
    for item in raw_results:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        if not url:
            continue
        results.append(
            {
                "title": str(item.get("title") or "")[:_MAX_TITLE_CHARS],
                "url": url,
                "snippet": str(
                    item.get("content") or item.get("snippet") or ""
                )[:_MAX_SNIPPET_CHARS],
            }
        )
        if len(results) >= max_results:
            break

    return {"query": query, "count": len(results), "results": results}


__all__ = ["web_search_tool"]
