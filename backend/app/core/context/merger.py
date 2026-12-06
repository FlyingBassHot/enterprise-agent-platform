"""Candidate merge, dedupe and source-limit helpers.

Ordering is deterministic and shared by the budget manager:

1. pinned items first (pinned candidates must never lose a dedupe to a
   non-pinned duplicate);
2. higher ``priority``;
3. higher ``relevance``;
4. fewer tokens (cheaper candidate wins a tie);
5. lexical ``id``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from app.core.context.types import ContextItem

DEFAULT_MERGE_LIMIT = 200


def _order_key(item: ContextItem) -> tuple[int, int, float, int, str]:
    return (
        0 if item.pinned else 1,
        -item.priority,
        -item.relevance,
        item.token_count,
        item.id,
    )


def _dedupe_key(item: ContextItem) -> tuple[str, str]:
    if item.reference_id:
        return ("reference", item.reference_id)
    return ("content", " ".join(item.content.split()))


def merge_items(
    items: Iterable[ContextItem], *, limit: int = DEFAULT_MERGE_LIMIT
) -> list[ContextItem]:
    """Dedupe, order and truncate candidates without mutating the input."""
    ordered = sorted(items, key=_order_key)

    seen: set[tuple[str, str]] = set()
    merged: list[ContextItem] = []
    for item in ordered:
        key = _dedupe_key(item)
        if key in seen:
            continue
        seen.add(key)
        merged.append(item)

    return merged[: max(0, limit)]


def apply_source_limits(
    items: Iterable[ContextItem], limits: Mapping[str, int]
) -> list[ContextItem]:
    """Keep items whose per-source cumulative tokens stay within ``limits``.

    Pinned items are always kept (and still count against their source).
    Sources absent from ``limits`` are unbounded.
    """
    used: dict[str, int] = {}
    kept: list[ContextItem] = []
    for item in items:
        limit = limits.get(item.source)
        consumed = used.get(item.source, 0)
        if not item.pinned and limit is not None and consumed + item.token_count > limit:
            continue
        used[item.source] = consumed + item.token_count
        kept.append(item)
    return kept
