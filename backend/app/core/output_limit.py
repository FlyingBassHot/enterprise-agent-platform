"""Output-token policy shared by model resolution and the runtime.

Mirrors OpenCode's request budgeting: the model's output limit is a ceiling,
then each request is fitted to the room the prompt leaves in its context
window. Thinking budget is capped at half of the fitted output limit so
reasoning cannot consume the answer/tool-call window.
"""

from __future__ import annotations

import math

OUTPUT_TOKEN_FALLBACK = 32_000
OUTPUT_TOKEN_MAX = 256_000
OUTPUT_TOKEN_MIN = 1_024
OUTPUT_WINDOW_HEADROOM = 0.01


def fit_output_limit(
    requested: int | None,
    context_window: int,
    prompt_tokens: int | None = None,
    *,
    headroom: float = OUTPUT_WINDOW_HEADROOM,
    reserve_tokens: int = 0,
) -> int:
    """Return the output budget for one model call.

    ``requested`` is the model's advertised output ceiling. When it is missing
    or invalid, use OpenCode's 32k fallback. Without prompt measurements there
    is nothing to fit against, so the ceiling is returned unchanged.
    """

    value = requested if requested and requested > 0 else OUTPUT_TOKEN_FALLBACK
    limit = min(int(value), OUTPUT_TOKEN_MAX)
    if prompt_tokens is None or context_window <= 0:
        return limit
    room = (
        math.floor(context_window * (1 - headroom))
        - max(0, int(prompt_tokens))
        - max(0, int(reserve_tokens))
    )
    return min(limit, max(OUTPUT_TOKEN_MIN, room))


def fit_thinking_budget(
    budget: int | None, max_tokens: int | None
) -> int | None:
    """Cap an explicit thinking budget at half of the output budget."""

    if budget is None or budget <= 0:
        return budget
    if max_tokens is None or max_tokens <= 0 or budget <= max_tokens / 2:
        return budget
    return max(1, int(max_tokens) // 2)


__all__ = [
    "OUTPUT_TOKEN_FALLBACK",
    "OUTPUT_TOKEN_MAX",
    "OUTPUT_TOKEN_MIN",
    "OUTPUT_WINDOW_HEADROOM",
    "fit_output_limit",
    "fit_thinking_budget",
]
