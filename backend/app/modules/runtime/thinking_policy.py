"""Phase-aware thinking-level selection.

The provider capability list is the source of truth. A requested level is
never sent blindly: when the model cannot honor it, the runtime downgrades to
the nearest supported level and reports the decision to the execution stream.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.modules.runtime.execution_phase import (
    PHASE_PLAN,
    PHASE_VERIFY,
    STRATEGY_PLAN_BUILD,
)

THINKING_LEVELS = ("off", "low", "medium", "high", "max")
_LEVEL_ORDER = {level: index for index, level in enumerate(THINKING_LEVELS)}


@dataclass(frozen=True, slots=True)
class ThinkingSelection:
    effort: str
    requested: str
    reason: str


def _nearest_supported(requested: str, allowed: set[str]) -> str:
    candidates = [item for item in allowed if item in _LEVEL_ORDER]
    if not candidates:
        # ``default`` means "send no explicit effort"; use it only when no
        # explicit level is advertised.
        return ""
    target = _LEVEL_ORDER.get(requested, _LEVEL_ORDER["medium"])
    return min(
        candidates,
        key=lambda item: (abs(_LEVEL_ORDER[item] - target), _LEVEL_ORDER[item]),
    )


def resolve_thinking_effort(
    *,
    level: str,
    phase: str,
    strategy: str,
    default_effort: str,
    allowed: list[str],
) -> ThinkingSelection:
    """Resolve an agent/phase level into a provider-safe effort string."""

    requested = (level or "auto").strip().lower()
    supported = {
        item.strip().lower()
        for item in allowed
        if str(item).strip()
    }
    reason = "agent"
    if requested == "off":
        return ThinkingSelection(effort="", requested=requested, reason=reason)
    if phase == PHASE_PLAN:
        # Planning is a cheap read-only pass even when Build is configured
        # for a stronger level. Explicit ``off`` still wins above.
        requested = "low"
        reason = "phase_plan"
    elif requested == "auto":
        if phase == PHASE_VERIFY:
            requested = "low"
            reason = "phase_verify"
        elif strategy == STRATEGY_PLAN_BUILD and not default_effort:
            requested = "medium"
            reason = "phase_build_default"
        else:
            requested = (default_effort or "").strip().lower()
            reason = "model_default"
    if requested in {"", "default"}:
        return ThinkingSelection(effort="", requested=requested, reason=reason)
    if requested == "off":
        return ThinkingSelection(effort="", requested=requested, reason=reason)
    if not supported:
        return ThinkingSelection(effort=requested, requested=requested, reason=reason)
    if requested in supported:
        return ThinkingSelection(effort=requested, requested=requested, reason=reason)
    selected = _nearest_supported(requested, supported)
    return ThinkingSelection(
        effort=selected,
        requested=requested,
        reason=f"{reason}_downgraded",
    )


__all__ = [
    "THINKING_LEVELS",
    "ThinkingSelection",
    "resolve_thinking_effort",
]
