"""Unified context engine: token-budgeted context assembly (P0 core)."""

from __future__ import annotations

from app.core.context.budget_manager import (
    DEFAULT_INPUT_TARGET,
    DEFAULT_SOURCE_SOFT_LIMITS,
    ContextBudgetManager,
)
from app.core.context.engine import ContextEngine
from app.core.context.inspector import ContextInspector
from app.core.context.merger import apply_source_limits, merge_items
from app.core.context.tokenizer import (
    count_message_tokens,
    count_messages_tokens,
    count_tokens,
)
from app.core.context.types import (
    BudgetReport,
    ContextBundle,
    ContextItem,
    ContextRequest,
    ModelProfile,
)

__all__: list[str] = [
    "DEFAULT_INPUT_TARGET",
    "DEFAULT_SOURCE_SOFT_LIMITS",
    "BudgetReport",
    "ContextBundle",
    "ContextBudgetManager",
    "ContextEngine",
    "ContextInspector",
    "ContextItem",
    "ContextRequest",
    "ModelProfile",
    "apply_source_limits",
    "count_message_tokens",
    "count_messages_tokens",
    "count_tokens",
    "merge_items",
]
