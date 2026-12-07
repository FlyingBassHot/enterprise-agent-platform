"""Execution-phase policy for the agent loop.

A phase is durable runtime state, not a prompt convention: it decides which
tool specs are exposed and is re-checked before any tool executes. Plan is
deliberately read-only, so a model that hallucinates a write call cannot make
progress until the runtime hands off to Build.
"""

from __future__ import annotations

from app.core.plan import PLAN_TOOL_NAME

STRATEGY_DIRECT = "direct"
STRATEGY_PLAN_BUILD = "plan_build"
EXECUTION_STRATEGIES = (STRATEGY_DIRECT, STRATEGY_PLAN_BUILD)

PHASE_PLAN = "plan"
PHASE_BUILD = "build"
PHASE_VERIFY = "verify"

PLAN_ALLOWED_TOOLS = frozenset(
    {
        PLAN_TOOL_NAME,
        "platform_current_time",
        "platform_read_artifact",
        "platform_parse_artifact",
        "platform_list_files",
        "platform_read_file",
        "platform_web_search",
        "platform_web_fetch",
        "platform_calculator",
        "platform_search_tools",
        "platform_capabilities",
    }
)

PLAN_PHASE_PROMPT = """\
## Execution phase: Plan

You are in the read-only planning phase. Do not write, replace, delete, run,
browse, or create artifacts. Investigate only with the read-only tools that
are exposed to you.

Produce a concise, executable plan with:
- the concrete steps and their order;
- the success criteria;
- the target files / artifacts (one artifact per independent deliverable);
- the risks or data you still need.

Call `platform_update_plan` with the steps, then give a short handoff summary.
The platform will switch to Build after this phase; do not claim the work is
already done."""

BUILD_PHASE_PROMPT = """\
## Execution phase: Build

The read-only planning phase is over. Execute the plan with the authorized
tools. Keep one deliverable per artifact, write large files in chunks with
`platform_write_file` append mode, and verify the result before claiming
completion. Do not repeat the whole plan; report only what changed."""


def phase_allows_tool(phase: str, tool_name: str) -> bool:
    """Return whether *tool_name* may execute in *phase*."""

    if phase != PHASE_PLAN:
        return True
    return tool_name in PLAN_ALLOWED_TOOLS


__all__ = [
    "BUILD_PHASE_PROMPT",
    "EXECUTION_STRATEGIES",
    "PHASE_BUILD",
    "PHASE_PLAN",
    "PHASE_VERIFY",
    "PLAN_ALLOWED_TOOLS",
    "PLAN_PHASE_PROMPT",
    "STRATEGY_DIRECT",
    "STRATEGY_PLAN_BUILD",
    "phase_allows_tool",
]
