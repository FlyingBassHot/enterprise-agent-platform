"""Read-only HTTP access to lazy platform capability discovery."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import require_permission
from app.core.contracts import UserContext
from app.infrastructure.database.session import get_db
from app.modules.agent.service import AgentService
from app.modules.capability.service import (
    CapabilityCategory,
    CapabilityManifestResponse,
    CapabilityResponse,
    CapabilityService,
)
from app.modules.permission.service import PermissionService
from app.modules.runtime.platform_prompt import (
    PLATFORM_KERNEL_PROMPT,
    PLATFORM_KERNEL_VERSION,
)

router = APIRouter(prefix="/capabilities", tags=["capabilities"])


class KernelPromptResponse(BaseModel):
    version: str
    prompt: str


@router.get("", response_model=CapabilityResponse)
async def list_capabilities(
    category: CapabilityCategory | None = Query(default=None),
    query: str | None = Query(default=None),
    agent_id: str | None = Query(default=None),
    include_unavailable: bool = Query(default=True),
    limit: int = Query(default=20, ge=1, le=50),
    user: UserContext = Depends(require_permission("tools:read")),
    db: AsyncSession = Depends(get_db),
):
    if agent_id is not None:
        agent = await AgentService(db).get_agent(agent_id, user)
        await PermissionService(db).require_resource_access(
            user,
            resource_type="agent",
            resource_id=agent.id,
            action="read",
            owner_id=agent.owner_id,
        )
    return await CapabilityService(db).query(
        user=user,
        agent_id=agent_id,
        category=category.value if category is not None else None,
        query=query,
        include_unavailable=include_unavailable,
        limit=limit,
    )


@router.get("/manifest", response_model=CapabilityManifestResponse)
async def get_capability_manifest(
    user: UserContext = Depends(require_permission("tools:read")),
    db: AsyncSession = Depends(get_db),
):
    """Stable metadata for every registered capability; no startup snapshot."""
    return await CapabilityService(db).manifest(user=user)


@router.get("/kernel", response_model=KernelPromptResponse)
async def get_kernel_prompt(
    _: UserContext = Depends(require_permission("tools:read")),
):
    return KernelPromptResponse(
        version=PLATFORM_KERNEL_VERSION,
        prompt=PLATFORM_KERNEL_PROMPT,
    )


__all__ = ["router"]
