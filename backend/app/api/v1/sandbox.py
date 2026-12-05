"""Authenticated Canvas code-execution endpoint.

The API only forwards validated arguments to the Docker-backed sandbox handler;
there is no host execution path here.
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.api.dependencies import require_permission
from app.core.contracts import ToolContext, UserContext
from app.modules.tool.builtin import sandbox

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
    actor: UserContext = Depends(require_permission("tools:execute")),
) -> SandboxRunResult:
    output = await sandbox.run_code_tool(
        payload.model_dump(exclude_none=True),
        ToolContext(user=actor, tool_name=sandbox.SANDBOX_TOOL_NAME),
    )
    return SandboxRunResult.model_validate(output)


__all__ = ["router"]
