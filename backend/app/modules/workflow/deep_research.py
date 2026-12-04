"""Deep research v2 helpers.

A frozen workflow definition cannot express "one search per planned query",
so the engine exposes a dedicated ``deep_research`` node instead of a generic
loop. This module owns the deterministic parts: query/gap-plan parsing, source
ranking, citation checking, and prompt/report shaping. The engine wires these
to the gateways.

v2 keeps the v1 configuration keys and defaults intact and adds:
``max_rounds`` (default 2) and ``followup_queries`` (default 2).
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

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

DEFAULT_MAX_ROUNDS = 2
MIN_ROUNDS = 1
MAX_ROUNDS = 3
DEFAULT_FOLLOWUP_QUERIES = 2
MIN_FOLLOWUP_QUERIES = 1
MAX_FOLLOWUP_QUERIES = 2

_MAX_QUERY_CHARS = 512
_MAX_TITLE_CHARS = 300
_MAX_SNIPPET_CHARS = 400
_MAX_GAP_SUMMARY_CHARS = 500
_MAX_GAP_TOTAL_CHARS = 6000

_PLANNER_SYSTEM = (
    "You are a deep research planner. Break the user's research question into "
    "2-4 distinct, specific web search queries that together cover the topic. "
    'Return ONLY a JSON object of the form {"queries": ["...", "..."]} with '
    "2-4 strings. No prose, no markdown."
)

_GAP_SYSTEM = (
    "You are a research gap analyst. Given a research question, the queries "
    "already used and summaries of the sources already read, identify what is "
    "still missing and propose new web search queries that would fill the gaps. "
    'Return ONLY a JSON object: {"missing": ["..."], "queries": ["..."]}. '
    "All queries must be different from the previous queries. "
    "No prose, no markdown."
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
_CITATION_RE = re.compile(r"\[(\d{1,3})\]")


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


def citation_retry_messages(
    question: str, sources: Sequence[ResearchSource], draft: str
) -> list[ChatMessage]:
    instruction = (
        "Your previous report did not contain any valid inline citations. "
        f"Rewrite the full report and cite every material claim inline as "
        f"[1] to [{len(sources)}], matching the supplied sources. Keep the "
        "required sections and do not add a Sources section."
    )
    return [
        *synthesis_messages(question, sources),
        ChatMessage(role="assistant", content=draft[:6000]),
        ChatMessage(role="user", content=instruction),
    ]


def gap_analysis_messages(
    question: str,
    previous_queries: Sequence[str],
    entries: Iterable[dict[str, Any]],
    maximum: int,
) -> list[ChatMessage]:
    summaries: list[str] = []
    total = 0
    for entry in entries:
        if not entry.get("fetch_ok") or not entry.get("content"):
            continue
        title = str(entry.get("fetch_title") or entry.get("title") or entry["url"])
        url = str(entry.get("source_url") or entry["url"])
        excerpt = " ".join(str(entry.get("content") or "").split())[
            :_MAX_GAP_SUMMARY_CHARS
        ]
        block = f"- {title} ({url})\n  {excerpt}"
        if total + len(block) > _MAX_GAP_TOTAL_CHARS:
            break
        summaries.append(block)
        total += len(block)
    previous = "\n".join(f"- {query}" for query in previous_queries) or "- (none)"
    sources = "\n\n".join(summaries) or "(no fetched sources)"
    user = (
        f"Research question:\n{question}\n\n"
        f"Previous search queries:\n{previous}\n\n"
        f"Current source summaries:\n{sources}"
    )
    system = (
        _GAP_SYSTEM
        + f" Return at most {maximum} queries, all different from the previous ones."
    )
    return [
        ChatMessage(role="system", content=system),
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


def _clean_queries(
    raw_queries: Iterable[Any],
    *,
    maximum: int,
    exclude: Iterable[str] = (),
) -> list[str]:
    seen = {
        " ".join(str(query).split())[:_MAX_QUERY_CHARS].casefold()
        for query in exclude
    }
    cleaned: list[str] = []
    for query in raw_queries:
        value = " ".join(str(query).split())[:_MAX_QUERY_CHARS]
        key = value.casefold()
        if value and key not in seen:
            seen.add(key)
            cleaned.append(value)
        if len(cleaned) >= maximum:
            break
    return cleaned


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

    cleaned = _clean_queries(queries, maximum=maximum)
    if len(cleaned) == 1 and cleaned[0].casefold() != question.strip().casefold():
        cleaned.append(question.strip()[:_MAX_QUERY_CHARS])
    if len(cleaned) < MIN_QUERIES:
        raise ValueError(
            f"could not plan at least {MIN_QUERIES} distinct search queries"
        )
    return cleaned[:maximum]


def parse_gap_plan(
    raw: str, *, maximum: int, exclude: Iterable[str] = ()
) -> tuple[list[str], list[str]]:
    """Return (follow-up queries, missing topics); malformed output is empty."""

    payload = _load_json_payload(raw or "")
    if isinstance(payload, dict):
        raw_queries = payload.get("queries") or payload.get("search_queries") or []
        raw_missing = payload.get("missing") or payload.get("gaps") or []
    elif isinstance(payload, list):
        raw_queries = payload
        raw_missing = []
    else:
        return [], []
    if not isinstance(raw_queries, list):
        return [], []
    missing = [
        " ".join(str(item).split())[:200]
        for item in (raw_missing if isinstance(raw_missing, list) else [])
        if str(item).strip()
    ][:5]
    queries = _clean_queries(
        _as_query_list(raw_queries), maximum=maximum, exclude=exclude
    )
    return queries, missing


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


def merge_candidates(
    entries: dict[str, dict[str, Any]],
    batches: Sequence[Sequence[dict[str, str]]],
    *,
    round_number: int = 1,
) -> None:
    """Merge one round of search results into the accumulated URL entries."""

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
                    "first_round": round_number,
                    "fetch_ok": False,
                    "fetch_attempted": False,
                    "content": "",
                }
                continue
            entry["hits"] += 1
            entry["rank"] = min(entry["rank"], position)
            if not entry["title"] and item.get("title"):
                entry["title"] = item["title"]
            if not entry["snippet"] and item.get("snippet"):
                entry["snippet"] = item["snippet"]


def _snippet_richness(entry: dict[str, Any]) -> int:
    return min(len(str(entry.get("snippet") or "")) // 200, 2)


def _content_richness(entry: dict[str, Any]) -> int:
    return min(len(str(entry.get("content") or "")) // 800, 3)


def quality_score(entry: dict[str, Any]) -> int:
    """Deterministic source score: hits, fetch success and content richness."""

    return (
        int(entry.get("hits") or 0) * 10
        + (4 if entry.get("fetch_ok") else 0)
        + (4 if entry.get("content") else 0)
        + _snippet_richness(entry)
        + _content_richness(entry)
    )


def _ordered_entries(entries: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        entries,
        key=lambda entry: (
            -quality_score(entry),
            -int(entry.get("hits") or 0),
            int(entry.get("rank") or 0),
            int(entry.get("order") or 0),
        ),
    )


def select_prefetch_candidates(
    entries: Iterable[dict[str, Any]],
    *,
    limit: int,
    exclude: Iterable[str] = (),
) -> list[dict[str, Any]]:
    """Pick the next URLs to fetch, skipping attempted or already-fetched ones."""

    excluded = set(exclude)
    pool = [
        entry
        for entry in entries
        if entry["url"] not in excluded
        and not entry.get("fetch_attempted")
        and not entry.get("fetch_ok")
    ]
    ordered = sorted(
        pool,
        key=lambda entry: (
            -(int(entry.get("hits") or 0) * 10 + _snippet_richness(entry)),
            int(entry.get("rank") or 0),
            int(entry.get("order") or 0),
        ),
    )
    return ordered[: max(0, limit)]


def rank_candidates(
    batches: Sequence[Sequence[dict[str, str]]], *, limit: int
) -> list[dict[str, Any]]:
    """v1-compatible pre-fetch ranking (hits, then search position)."""

    entries: dict[str, dict[str, Any]] = {}
    merge_candidates(entries, batches)
    ordered = sorted(
        entries.values(),
        key=lambda entry: (
            -(int(entry["hits"]) * 10 + _snippet_richness(entry)),
            int(entry["rank"]),
            int(entry["order"]),
        ),
    )
    return [
        {
            "url": entry["url"],
            "title": entry["title"],
            "snippet": entry["snippet"],
            "hits": entry["hits"],
            "rank": entry["rank"],
            "order": entry["order"],
        }
        for entry in ordered[: max(0, limit)]
    ]


def _domain(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def select_quality_sources(
    entries: Iterable[dict[str, Any]], *, limit: int
) -> list[dict[str, Any]]:
    """Keep the best fetched sources with deterministic domain diversity.

    Ordering uses cross-query hits, fetch success/content richness and a
    domain-diversity pass (one source per domain before filling duplicates).
    """

    eligible = [
        entry
        for entry in entries
        if entry.get("fetch_ok") and entry.get("content")
    ]
    ordered = _ordered_entries(eligible)
    selected: list[dict[str, Any]] = []
    selected_urls: set[str] = set()
    domains: set[str] = set()
    for entry in ordered:
        if len(selected) >= limit:
            break
        domain = _domain(str(entry.get("source_url") or entry["url"]))
        if domain and domain in domains:
            continue
        selected.append(entry)
        selected_urls.add(entry["url"])
        if domain:
            domains.add(domain)
    for entry in ordered:
        if len(selected) >= limit:
            break
        if entry["url"] in selected_urls:
            continue
        selected.append(entry)
        selected_urls.add(entry["url"])
    return selected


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


def sources_from_entries(
    entries: Iterable[dict[str, Any]], *, max_chars: int
) -> list[ResearchSource]:
    """Materialize quality-ranked entries into report sources."""

    sources: list[ResearchSource] = []
    for index, entry in enumerate(entries, start=1):
        url = str(entry.get("source_url") or entry["url"])
        title = str(entry.get("fetch_title") or entry.get("title") or url)
        snippet = str(entry.get("snippet") or "")
        content = str(entry.get("content") or "")
        sources.append(
            ResearchSource(
                index=index,
                title=title[:_MAX_TITLE_CHARS] or url,
                url=url,
                snippet=snippet[:_MAX_SNIPPET_CHARS] or content[:240],
                content=content[:max_chars],
            )
        )
    return sources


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


def citation_check(text: str, source_count: int) -> dict[str, Any]:
    """Validate inline [n] citations against the [1..source_count] range."""

    found = [int(match) for match in _CITATION_RE.findall(text or "")]
    cited = sorted({number for number in found if 1 <= number <= source_count})
    invalid = sorted(
        {number for number in found if number < 1 or number > source_count}
    )
    has_valid = bool(cited)
    coverage = round(len(cited) / source_count, 3) if source_count else 0.0
    return {
        "ok": has_valid and not invalid,
        "valid": has_valid,
        "valid_count": len(cited),
        "cited": cited,
        "invalid": invalid,
        "coverage": coverage,
        "retried": False,
        "source_count": source_count,
    }


def format_report(body: str, sources: Sequence[ResearchSource]) -> str:
    lines = [body.strip(), "", "## Sources", ""]
    for source in sources:
        lines.append(f"{source.index}. [{source.title}]({source.url})")
    return "\n".join(lines).strip()


__all__ = [
    "DEFAULT_FOLLOWUP_QUERIES",
    "DEFAULT_MAX_QUERIES",
    "DEFAULT_MAX_ROUNDS",
    "DEFAULT_MAX_SOURCE_CHARS",
    "DEFAULT_MAX_SOURCES",
    "DEFAULT_RESULTS_PER_QUERY",
    "FETCH_TOOL",
    "MAX_FOLLOWUP_QUERIES",
    "MAX_QUERIES",
    "MAX_ROUNDS",
    "MAX_SOURCES",
    "MIN_FOLLOWUP_QUERIES",
    "MIN_QUERIES",
    "MIN_ROUNDS",
    "ResearchSource",
    "SEARCH_TOOL",
    "build_source",
    "citation_check",
    "citation_payload",
    "citation_retry_messages",
    "format_report",
    "gap_analysis_messages",
    "merge_candidates",
    "normalize_search_results",
    "parse_gap_plan",
    "parse_query_plan",
    "planning_messages",
    "quality_score",
    "rank_candidates",
    "research_tool_call_id",
    "select_prefetch_candidates",
    "select_quality_sources",
    "sources_from_entries",
    "synthesis_messages",
]
