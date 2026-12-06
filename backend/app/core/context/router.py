"""Admin API for the unified context inspector.

The inspector stores aggregate budget accounting only; item rows are dropped
before recording, so these endpoints never expose prompt content.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query

from app.api.dependencies import require_superuser
from app.core.context.registry import get_context_inspector
from app.core.context.types import BudgetReport
from app.core.exceptions import NotFoundError

router = APIRouter(prefix="/context-inspector", tags=["context-inspector"])


@router.get("/summary")
async def context_summary(
    _user: Any = Depends(require_superuser),
) -> dict[str, Any]:
    return get_context_inspector().summary()


@router.get("/recent", response_model=list[BudgetReport])
async def context_recent(
    limit: int = Query(default=50, ge=1, le=200),
    _user: Any = Depends(require_superuser),
) -> list[BudgetReport]:
    return get_context_inspector().recent(limit)


@router.get("/{execution_id}", response_model=BudgetReport)
async def context_report(
    execution_id: str,
    _user: Any = Depends(require_superuser),
) -> BudgetReport:
    report = get_context_inspector().get(execution_id)
    if report is None:
        raise NotFoundError(f"no context report for execution {execution_id}")
    return report


__all__ = ["router"]
