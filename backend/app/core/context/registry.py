"""Process-wide context inspector singleton.

The runtime records every model-call budget report into one inspector so the
admin API can summarize recent context allocations without wiring a dependency
through every gateway.
"""

from __future__ import annotations

from threading import Lock

from app.core.context.inspector import ContextInspector

_inspector: ContextInspector | None = None
_lock = Lock()


def get_context_inspector() -> ContextInspector:
    global _inspector
    if _inspector is None:
        with _lock:
            if _inspector is None:
                _inspector = ContextInspector()
    return _inspector


def reset_context_inspector() -> ContextInspector:
    """Replace the singleton; tests use this to isolate recorded reports."""

    global _inspector
    with _lock:
        _inspector = ContextInspector()
    return _inspector


__all__ = ["get_context_inspector", "reset_context_inspector"]
