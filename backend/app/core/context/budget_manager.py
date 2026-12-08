"""Token budget allocation for one model call.

The manager never truncates mandatory messages. Candidates are deduped, ordered
and selected against per-source soft limits plus one global input target.
Pinned candidates are always injected and only produce warnings when they
exceed a soft limit, matching the P0 rule that critical context is never
silently dropped.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Mapping
from typing import Final

from app.core.context.merger import merge_items
from app.core.context.tokenizer import count_messages_tokens, count_tokens
from app.core.context.types import BudgetReport, ContextItem, ContextRequest

DEFAULT_INPUT_TARGET: Final[int] = 16000

DEFAULT_SOURCE_SOFT_LIMITS: Final[dict[str, int]] = {
    "system": 2000,
    "history": 4000,
    "memory": 600,
    "knowledge": 3000,
    "experience": 800,
    "skill": 2000,
    "tools": 2000,
    "request": 3600,
    "tool_result": 3600,
}


def _item_order_key(item: ContextItem) -> tuple[int, float, int, str]:
    return (-item.priority, -item.relevance, item.token_count, item.id)


class ContextBudgetManager:
    """Computes hard limits, allocates candidates and returns injected items."""

    def __init__(
        self,
        source_soft_limits: Mapping[str, int] | None = None,
        *,
        default_input_target: int = DEFAULT_INPUT_TARGET,
    ) -> None:
        self._source_soft_limits = dict(source_soft_limits or {})
        self._default_input_target = default_input_target

    def limits_for(
        self, request: ContextRequest, *, scale: float = 1.0
    ) -> dict[str, int]:
        # Scale default source limits with the available context target. A
        # 32k target gets roughly 2x the history/skill room of the old fixed
        # 16k target; explicit request limits still win.
        factor = max(1.0, scale)
        limits = {
            source: max(1, int(tokens * factor))
            for source, tokens in DEFAULT_SOURCE_SOFT_LIMITS.items()
        }
        limits.update(self._source_soft_limits)
        if request.source_soft_limits:
            limits.update(request.source_soft_limits)
        return limits

    def compute_window(self, request: ContextRequest) -> tuple[int, int]:
        """Return ``(hard_input_limit, input_target)`` for the request model."""
        model = request.model
        # Output and safety headroom are the only reservations; input history
        # is fitted by compaction instead of a fixed reserve.
        reserve = model.safety_margin
        hard = max(
            0,
            model.context_window - model.max_output_tokens - reserve,
        )
        target = self._default_input_target if model.input_target is None else model.input_target
        return hard, max(0, min(hard, target))

    def allocate(self, request: ContextRequest) -> tuple[BudgetReport, list[ContextItem]]:
        model = request.model
        hard, target = self.compute_window(request)
        reserve = model.safety_margin

        protocol_overhead = count_tokens(
            json.dumps(request.tools)
        )
        mandatory_tokens = count_messages_tokens(request.mandatory_messages)
        remaining = target - mandatory_tokens - protocol_overhead

        limits = self.limits_for(
            request, scale=(target / DEFAULT_INPUT_TARGET)
        )
        candidates = list(request.candidates)
        merged = merge_items(candidates)
        warnings: list[str] = []

        if mandatory_tokens > hard:
            warnings.append(
                f"mandatory messages ({mandatory_tokens} tokens) exceed hard input limit "
                f"({hard} tokens); mandatory content is not truncated"
            )
        elif mandatory_tokens > target:
            warnings.append(
                f"mandatory messages ({mandatory_tokens} tokens) exceed input target "
                f"({target} tokens); mandatory content is not truncated"
            )
        elif remaining < 0:
            warnings.append(
                f"mandatory messages and protocol overhead exceed input target by "
                f"{-remaining} tokens"
            )

        allocated: dict[str, int] = defaultdict(int)
        injected: dict[str, int] = defaultdict(int)
        used: dict[str, int] = defaultdict(int)
        for item in merged:
            allocated[item.source] += item.token_count

        selected: list[ContextItem] = []
        pinned_items = [item for item in merged if item.pinned]
        other_items = sorted(
            (item for item in merged if not item.pinned), key=_item_order_key
        )

        pinned_tokens = 0
        for item in pinned_items:
            selected.append(item)
            pinned_tokens += item.token_count
            used[item.source] += item.token_count
            limit = limits.get(item.source)
            if limit is not None and item.token_count > limit:
                warnings.append(
                    f"pinned item {item.id} ({item.source}) uses {item.token_count} tokens, "
                    f"above its soft limit of {limit}; injected anyway"
                )
        if pinned_tokens > max(remaining, 0):
            warnings.append(
                f"pinned items ({pinned_tokens} tokens) exceed remaining input budget "
                f"({max(remaining, 0)} tokens); injected anyway"
            )

        capacity = max(0, remaining - pinned_tokens)
        dropped_items = 0
        dropped_tokens = 0

        for item in other_items:
            limit = limits.get(item.source)
            if limit is not None and used[item.source] + item.token_count > limit:
                dropped_items += 1
                dropped_tokens += item.token_count
                continue
            if item.token_count > capacity:
                dropped_items += 1
                dropped_tokens += item.token_count
                continue
            selected.append(item)
            used[item.source] += item.token_count
            capacity -= item.token_count

        for item in selected:
            injected[item.source] += item.token_count

        if dropped_items:
            warnings.append(
                f"dropped {dropped_items} candidate items ({dropped_tokens} tokens) "
                f"to fit source soft limits and the input target"
            )

        selected_ids = {id(item) for item in selected}
        item_rows = [
            {
                "id": item.id,
                "source": item.source,
                "tokens": item.token_count,
                "priority": item.priority,
                "relevance": item.relevance,
                "injected": id(item) in selected_ids,
            }
            for item in merged
        ]

        report = BudgetReport(
            model=model.model,
            context_window=model.context_window,
            reserved_output=model.max_output_tokens,
            reserve_tokens=reserve,
            safety_margin=model.safety_margin,
            hard_input_limit=hard,
            input_target=target,
            mandatory_tokens=mandatory_tokens,
            protocol_overhead=protocol_overhead,
            remaining=remaining,
            allocated=dict(allocated),
            injected=dict(injected),
            dropped={
                source: tokens - injected.get(source, 0)
                for source, tokens in allocated.items()
                if tokens - injected.get(source, 0) > 0
            },
            candidate_items=len(merged),
            injected_items=len(selected),
            compressed_before_tokens=sum(item.token_count for item in candidates),
            compressed_after_tokens=sum(item.token_count for item in merged),
            retrieval_latency_ms=0.0,
            cache_hit=False,
            warnings=warnings,
            items=item_rows,
        )
        return report, selected


__all__: list[str] = [
    "DEFAULT_INPUT_TARGET",
    "DEFAULT_SOURCE_SOFT_LIMITS",
    "ContextBudgetManager",
]
