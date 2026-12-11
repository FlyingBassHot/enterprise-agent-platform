"""Authenticated Canvas code-execution endpoint.

The API only forwards validated arguments to the Docker-backed sandbox handler;
there is no host execution path here. Execution goes through ToolService so the
call is audited and subject to the per-user tool blacklist.
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import get_current_user
from app.core.contracts import ToolInvocation, UserContext
from app.core.exceptions import PermissionDeniedError, ToolError
from app.infrastructure.database.session import get_db
from app.modules.tool.builtin import sandbox
from app.modules.tool.service import ToolService

router = APIRouter(prefix="/sandbox", tags=["sandbox"])


class SandboxRunRequest(BaseModel):
    code: str = Field(min_length=1, max_length=100_000)
    language: Literal["python", "javascript"] = "python"
    timeout_seconds: int | None = Field(default=None, ge=1, le=30)


class SandboxRunResult(BaseModel):
    stdout: str
    stderr: str
    exit_code: int
    duration_ms: int
    timed_out: bool
    truncated: bool


@router.post("/run", response_model=SandboxRunResult)
async def run_sandbox(
    payload: SandboxRunRequest,
    actor: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> SandboxRunResult:
    # The authenticated user submits the code directly from the Canvas, so this
    # request is itself the approval a risk-based gate would otherwise ask for.
    result = await ToolService(db).execute(
        ToolInvocation(
            tool_name=sandbox.SANDBOX_TOOL_NAME,
            arguments=payload.model_dump(exclude_none=True),
            user_id=actor.user_id,
            approved=True,
        ),
        actor,
    )
    if result.status == "denied":
        raise PermissionDeniedError(result.error or "工具调用被拒绝")
    if not result.ok:
        raise ToolError(result.error or "沙箱执行失败")
    return SandboxRunResult.model_validate(result.output)


__all__ = ["router"]
