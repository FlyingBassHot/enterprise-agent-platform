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
                f"必选消息（{mandatory_tokens} 个 token）超过输入硬性上限"
                f"（{hard} 个 token）；必选内容不会被截断"
            )
        elif mandatory_tokens > target:
            warnings.append(
                f"必选消息（{mandatory_tokens} 个 token）超过输入目标"
                f"（{target} 个 token）；必选内容不会被截断"
            )
        elif remaining < 0:
            warnings.append(
                f"必选消息与协议开销超出输入目标 {-remaining} 个 token"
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
                    f"固定项 {item.id}（{item.source}）使用 {item.token_count} 个 token，"
                    f"超过其软性上限 {limit}；仍然注入"
                )
        if pinned_tokens > max(remaining, 0):
            warnings.append(
                f"固定项（{pinned_tokens} 个 token）超出剩余输入预算"
                f"（{max(remaining, 0)} 个 token）；仍然注入"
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
                f"为适配来源软性上限与输入目标，丢弃了 {dropped_items} 个候选项"
                f"（{dropped_tokens} 个 token）"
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
