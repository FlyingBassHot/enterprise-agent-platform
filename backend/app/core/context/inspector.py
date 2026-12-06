"""Thread-safe in-memory ring of recent budget reports.

The inspector is a debugging surface, not a transcript store. By default it
keeps aggregate statistics only (per-item rows are discarded) and no report ever
contains message content, so private text cannot leak through it.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime
from threading import Lock
from typing import Any

from app.core.context.types import BudgetReport

MAX_ENTRIES = 512


@dataclass(frozen=True, slots=True)
class _Entry:
    execution_id: str
    report: BudgetReport


class ContextInspector:
    """Bounded, thread-safe record of the latest context allocations."""

    max_entries = MAX_ENTRIES

    def __init__(self, max_entries: int = MAX_ENTRIES) -> None:
        if max_entries <= 0:
            raise ValueError("max_entries must be positive")
        self._entries: deque[_Entry] = deque(maxlen=max_entries)
        self._lock = Lock()
        self._last_updated_at: datetime | None = None

    def record(
        self,
        execution_id: str,
        report: BudgetReport,
        *,
        detail: bool = False,
    ) -> None:
        """Store a snapshot of ``report``.

        With ``detail=False`` the per-item rows are discarded, leaving only
        aggregates; ``detail=True`` keeps the rows (id/source/tokens/flags,
        still never content).
        """
        snapshot = report.model_copy(deep=True)
        if not detail:
            snapshot = snapshot.model_copy(update={"items": []})
        with self._lock:
            self._entries.append(_Entry(execution_id=execution_id, report=snapshot))
            self._last_updated_at = datetime.now(UTC)

    def get(self, execution_id: str) -> BudgetReport | None:
        with self._lock:
            for entry in reversed(self._entries):
                if entry.execution_id == execution_id:
                    return entry.report
        return None

    def recent(self, limit: int = 50) -> list[BudgetReport]:
        if limit <= 0:
            return []
        with self._lock:
            entries = list(self._entries)[-limit:]
        return [entry.report for entry in reversed(entries)]

    def summary(self) -> dict[str, Any]:
        with self._lock:
            entries = list(self._entries)
            last_updated_at = self._last_updated_at

        executions = len(entries)
        total_input_tokens = 0
        total_saved_tokens = 0
        total_candidates = 0
        total_injected = 0
        for entry in entries:
            report = entry.report
            total_input_tokens += (
                report.mandatory_tokens
                + report.protocol_overhead
                + sum(report.injected.values())
            )
            total_saved_tokens += (
                max(0, report.compressed_before_tokens - report.compressed_after_tokens)
                + sum(report.dropped.values())
            )
            total_candidates += report.candidate_items
            total_injected += report.injected_items

        return {
            "executions": executions,
            "total_input_tokens": total_input_tokens,
            "total_saved_tokens": total_saved_tokens,
            "avg_candidates": total_candidates / executions if executions else 0.0,
            "avg_injected": total_injected / executions if executions else 0.0,
            "last_updated_at": last_updated_at.isoformat() if last_updated_at else None,
        }
