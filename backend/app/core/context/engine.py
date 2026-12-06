"""Unified context engine entry point (P0 core, not yet wired into runtime)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.core.context.budget_manager import ContextBudgetManager
from app.core.context.inspector import ContextInspector
from app.core.context.types import ContextBundle, ContextRequest

if TYPE_CHECKING:
    from app.core.config import Settings

DEFAULT_EXECUTION_ID = "default"


class ContextEngine:
    """Assembles a budget-compliant :class:`ContextBundle` for one model call."""

    def __init__(
        self,
        settings: Settings | None = None,
        inspector: ContextInspector | None = None,
    ) -> None:
        self.settings = settings
        self.inspector = inspector
        self.budget_manager = ContextBudgetManager()

    @classmethod
    def from_settings(cls, settings: Settings | None = None) -> ContextEngine:
        if settings is None:
            from app.core.config import get_settings

            settings = get_settings()
        return cls(settings=settings, inspector=ContextInspector())

    def build(self, request: ContextRequest) -> ContextBundle:
        report, injected = self.budget_manager.allocate(request)

        messages = [dict(message) for message in request.mandatory_messages]
        for item in injected:
            messages.append(
                {
                    "role": "system",
                    "content": item.content,
                    "metadata": {
                        "source": item.source,
                        "reference_id": item.reference_id,
                    },
                }
            )

        bundle = ContextBundle(
            messages=messages,
            tools=list(request.tools),
            citations=list(request.citations),
            items=list(injected),
            report=report,
        )

        if self.inspector is not None:
            self.inspector.record(self._execution_id(request), report)

        return bundle

    @staticmethod
    def _execution_id(request: ContextRequest) -> str:
        return request.execution_id or DEFAULT_EXECUTION_ID


__all__: list[str] = ["DEFAULT_EXECUTION_ID", "ContextEngine"]
