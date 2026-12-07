"""Turn-level policy shared by the agent loop.

The loop treats a model response as an outcome, not as a final answer by
default.  In particular, a provider ``length`` stop is a continuation point;
it only becomes a terminal failure after a bounded number of continuations.
"""

from __future__ import annotations

from enum import StrEnum

MAX_OUTPUT_LIMIT_CONTINUATIONS = 2

LENGTH_CONTINUATION_PROMPT = (
    "Your last response hit the output token limit (stop reason: length). "
    "Do not apologize, recap, or repeat yourself. Break the remaining work "
    "into smaller pieces. If a file is required, use platform_write_file "
    "with append=true for chunks, then create_artifact(source_path=...)."
)


class TurnOutcome(StrEnum):
    COMPLETE = "complete"
    TOOL_USE = "tool_use"
    LENGTH_CONTINUATION = "length_continuation"
    OUTPUT_LIMIT = "output_limit"
    REASONING_EXHAUSTED = "reasoning_exhausted"
    CONTEXT_OVERFLOW = "context_overflow"
    PROVIDER_RETRY = "provider_retry"
    FAILED = "failed"


def bounded_length_outcome(continuations: int) -> TurnOutcome:
    """Return a continuation or terminal outcome for a ``length`` stop."""

    if continuations < MAX_OUTPUT_LIMIT_CONTINUATIONS:
        return TurnOutcome.LENGTH_CONTINUATION
    return TurnOutcome.OUTPUT_LIMIT


__all__ = [
    "LENGTH_CONTINUATION_PROMPT",
    "MAX_OUTPUT_LIMIT_CONTINUATIONS",
    "TurnOutcome",
    "bounded_length_outcome",
]
