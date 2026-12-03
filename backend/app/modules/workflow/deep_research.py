"""Deep research v1 helpers.

A frozen workflow definition cannot express "one search per planned query",
so the engine exposes a dedicated ``deep_research`` node instead of a generic
loop. This module owns the deterministic parts (query-plan parsing, source
ranking, prompt/report shaping); the engine wires them to the gateways.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from app.core.contracts import ChatMessage

SEARCH_TOOL = "platform_web_search"
FETCH_TOOL = "platform_web_fetch"

MIN_QUERIES = 2
MAX_QUERIES = 4
DEFAULT_MAX_QUERIES = 3
DEFAULT_RESULTS_PER_QUERY = 5
DEFAULT_MAX_SOURCES = 4
DEFAULT_MAX_SOURCE_CHARS = 4000
MAX_SOURCES = 8

_MAX_QUERY_CHARS = 512
_MAX_TITLE_CHARS = 300
_MAX_SNIPPET_CHARS = 400

_PLANNER_SYSTEM = (
    "You are a deep research planner. Break the user's research question into "
    "2-4 distinct, specific web search queries that together cover the topic. "
    'Return ONLY a JSON object of the form {"queries": ["...", "..."]} with '
    "2-4 strings. No prose, no markdown."
)

_SYNTHESIS_SYSTEM = (
    "You are a research analyst. Answer the research question using ONLY the "
    "numbered sources supplied by the user. Write a structured Markdown report "
    "with exactly these sections: '# <short title>', '## Summary', "
    "'## Key findings', '## Evidence and analysis', '## Limitations'. "
    "Cite every material claim inline as [1], [2] and so on, matching the "
    "source numbers. Never invent sources or facts. Do not add a Sources "
    "section: the platform appends the numbered source list. If the sources "
    "are insufficient, say so under Limitations. Write in the language of the "
    "research question."
)

_QUERY_LINE_RE = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+(.+?)\s*$")


def research_tool_call_id(node_id: str, phase: str, index: int, payload: str) -> str:
    """Idempotency key for a research tool call; distinct payloads never alias."""

    digest = hashlib.sha1(payload.encode("utf-8")).hexdigest()[:8]
    return f"research:{node_id}:{phase}:{index}:{digest}"


@dataclass(frozen=True, slots=True)
class ResearchSource:
    index: int
    title: str
    url: str
    snippet: str
    content: str


def planning_messages(question: str) -> list[ChatMessage]:
    return [
        ChatMessage(role="system", content=_PLANNER_SYSTEM),
        ChatMessage(role="user", content=f"Research question:\n{question}"),
    ]


def synthesis_messages(
    question: str, sources: Sequence[ResearchSource]
) -> list[ChatMessage]:
    blocks = [
        f"[{source.index}] {source.title}\nURL: {source.url}\nExcerpt: {source.content}"
        for source in sources
    ]
    user = (
        f"Research question:\n{question}\n\n"
        "Sources:\n\n" + "\n\n".join(blocks)
    )
    return [
        ChatMessage(role="system", content=_SYNTHESIS_SYSTEM),
        ChatMessage(role="user", content=user),
    ]


def _as_query_list(value: Any) -> list[str]:
    queries: list[str] = []
    for item in value:
        if isinstance(item, str):
            candidate = item
        elif isinstance(item, dict):
            candidate = item.get("query") or item.get("q") or ""
        else:
            continue
        if isinstance(candidate, str) and candidate.strip():
            queries.append(candidate)
    return queries


def _load_json_payload(text: str) -> Any:
    for left, right in (("{", "}"), ("[", "]")):
        start = text.find(left)
        end = text.rfind(right)
        if start == -1 or end <= start:
            continue
        try:
            return json.loads(text[start : end + 1])
        except (TypeError, ValueError):
            continue
    return None


def parse_query_plan(raw: str, *, question: str, maximum: int) -> list[str]:
    """Extract 2-N distinct queries from model output, or fail clearly."""

    text = (raw or "").strip()
    if not text:
        raise ValueError("the planner returned an empty response")

    queries: list[str] = []
    payload = _load_json_payload(text)
    if isinstance(payload, dict):
        for key in ("queries", "search_queries", "plan"):
            value = payload.get(key)
            if isinstance(value, list):
                queries = _as_query_list(value)
                break
    elif isinstance(payload, list):
        queries = _as_query_list(payload)

    if not queries:
        bullet_lines = [
            match.group(1) for line in text.splitlines() if (match := _QUERY_LINE_RE.match(line))
        ]
        if bullet_lines:
            queries = bullet_lines
        else:
            queries = [
                line.strip()
                for line in text.splitlines()
                if line.strip()
                and not line.strip().endswith(":")
                and not line.strip().startswith(("{", "[", "}", "]"))
            ]

    cleaned: list[str] = []
    seen: set[str] = set()
    for query in queries:
        value = " ".join(str(query).split())[:_MAX_QUERY_CHARS]
        key = value.casefold()
        if value and key not in seen:
            seen.add(key)
            cleaned.append(value)
        if len(cleaned) >= maximum:
            break

    if len(cleaned) == 1 and cleaned[0].casefold() != question.strip().casefold():
        cleaned.append(question.strip()[:_MAX_QUERY_CHARS])
    if len(cleaned) < MIN_QUERIES:
        raise ValueError(
            f"could not plan at least {MIN_QUERIES} distinct search queries"
        )
    return cleaned[:maximum]


def normalize_search_results(output: Any) -> list[dict[str, str]]:
    if isinstance(output, str):
        try:
            output = json.loads(output)
        except (TypeError, ValueError):
            return []
    if not isinstance(output, dict):
        return []
    raw_results = output.get("results")
    if not isinstance(raw_results, list):
        return []
    results: list[dict[str, str]] = []
    for item in raw_results:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        if not url.startswith(("http://", "https://")):
            continue
        results.append(
            {
                "title": str(item.get("title") or "").strip()[:_MAX_TITLE_CHARS],
                "url": url,
                "snippet": str(item.get("snippet") or "").strip()[:_MAX_SNIPPET_CHARS],
            }
        )
    return results


def rank_candidates(
    batches: Sequence[Sequence[dict[str, str]]], *, limit: int
) -> list[dict[str, Any]]:
    """Rank URLs by how many queries found them, then by search position."""

    entries: dict[str, dict[str, Any]] = {}
    for batch in batches:
        for position, item in enumerate(batch):
            url = item["url"]
            entry = entries.get(url)
            if entry is None:
                entries[url] = {
                    "url": url,
                    "title": item.get("title") or "",
                    "snippet": item.get("snippet") or "",
                    "hits": 1,
                    "rank": position,
                    "order": len(entries),
                }
                continue
            entry["hits"] += 1
            entry["rank"] = min(entry["rank"], position)
            if not entry["title"] and item.get("title"):
                entry["title"] = item["title"]
            if not entry["snippet"] and item.get("snippet"):
                entry["snippet"] = item["snippet"]

    ranked = sorted(
        entries.values(),
        key=lambda entry: (-entry["hits"], entry["rank"], entry["order"]),
    )
    return ranked[: max(0, limit)]


def build_source(
    index: int,
    candidate: dict[str, Any],
    fetched: Any,
    *,
    max_chars: int,
) -> ResearchSource | None:
    if not isinstance(fetched, dict):
        return None
    text = str(fetched.get("text") or "").strip()
    if not text:
        return None
    url = str(fetched.get("final_url") or fetched.get("url") or candidate["url"])
    title = str(fetched.get("title") or candidate.get("title") or url).strip()
    snippet = str(candidate.get("snippet") or "").strip()
    if not snippet:
        snippet = " ".join(text.split())[:240]
    return ResearchSource(
        index=index,
        title=title[:_MAX_TITLE_CHARS] or url,
        url=url,
        snippet=snippet[:_MAX_SNIPPET_CHARS],
        content=text[:max_chars],
    )


def citation_payload(sources: Sequence[ResearchSource]) -> list[dict[str, Any]]:
    return [
        {
            "index": source.index,
            "label": f"W{source.index}",
            "title": source.title,
            "url": source.url,
            "snippet": source.snippet,
            "source": "web_fetch",
        }
        for source in sources
    ]


def format_report(body: str, sources: Sequence[ResearchSource]) -> str:
    lines = [body.strip(), "", "## Sources", ""]
    for source in sources:
        lines.append(f"{source.index}. [{source.title}]({source.url})")
    return "\n".join(lines).strip()


__all__ = [
    "DEFAULT_MAX_QUERIES",
    "DEFAULT_MAX_SOURCE_CHARS",
    "DEFAULT_MAX_SOURCES",
    "DEFAULT_RESULTS_PER_QUERY",
    "FETCH_TOOL",
    "MAX_QUERIES",
    "MAX_SOURCES",
    "MIN_QUERIES",
    "ResearchSource",
    "SEARCH_TOOL",
    "build_source",
    "citation_payload",
    "format_report",
    "normalize_search_results",
    "parse_query_plan",
    "planning_messages",
    "rank_candidates",
    "synthesis_messages",
]
