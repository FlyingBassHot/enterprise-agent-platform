"""Long-term memory API: user CRUD/switches plus the superuser admin surface."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import get_current_user
from app.core.contracts import UserContext
from app.core.exceptions import PermissionDeniedError, ValidationError
from app.core.logging import request_id_var
from app.infrastructure.database.session import get_db
from app.modules.audit_log.service import AuditService
from app.modules.memory.management_service import MemoryManagementService
from app.modules.memory.schemas import (
    AdminMemoryStats,
    AdminMemoryUser,
    MemoryConsolidateRequest,
    MemoryConsolidationRunOut,
    MemoryCreate,
    MemoryDetailOut,
    MemoryOut,
    MemoryResolveRequest,
    MemoryScope,
    MemorySettingsOut,
    MemorySettingsUpdate,
    MemorySourceOut,
    MemoryStats,
    MemoryUpdate,
    MemoryVersionOut,
)

router = APIRouter(prefix="/memories", tags=["memories"])
admin_router = APIRouter(prefix="/admin/memories", tags=["admin-memories"])

# §4: platform admins may read other users' memory by default (audited), but
# writing/removing another user's memory requires an independent permission.
MEMORY_ADMIN_READ = "memory:read_all"
MEMORY_ADMIN_WRITE = "memory:write_all"


async def require_memory_admin_read(
    user: UserContext = Depends(get_current_user),
) -> UserContext:
    if user.is_superuser or "admin" in user.roles or user.has(MEMORY_ADMIN_READ):
        return user
    raise PermissionDeniedError("Memory administration read access is required")


async def require_memory_admin_write(
    user: UserContext = Depends(get_current_user),
) -> UserContext:
    # Unlike reads, cross-user writes are never implied by the admin role or by
    # the superuser flag: they need the explicit, independently granted code.
    if user.has(MEMORY_ADMIN_WRITE):
        return user
    raise PermissionDeniedError(
        "Cross-user memory writes require the memory:write_all permission"
    )


@router.get("", response_model=list[MemoryOut])
async def list_memories(
    query: str | None = Query(default=None),
    kind: str | None = Query(default=None),
    scope: MemoryScope | None = Query(default=None),
    status: str | None = Query(default=None),
    workspace_id: str | None = Query(default=None),
    agent_id: str | None = Query(default=None),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=200, ge=1, le=500),
    user: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await MemoryManagementService(db).list_memories(
        user,
        query=query,
        kind=kind,
        scope=scope,
        status=status,
        workspace_id=workspace_id,
        agent_id=agent_id,
        offset=offset,
        limit=limit,
    )


@router.post("", response_model=MemoryOut, status_code=status.HTTP_201_CREATED)
async def create_memory(
    payload: MemoryCreate,
    user: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await MemoryManagementService(db).create_memory(
        user,
        content=payload.content,
        kind=payload.kind,
        confidence=payload.confidence,
        agent_id=payload.agent_id,
        conversation_id=payload.conversation_id,
        scope=payload.scope,
        workspace_id=payload.workspace_id,
        confirm_scope=payload.confirm_scope,
    )


@router.get("/stats", response_model=MemoryStats)
async def memory_stats(
    user: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await MemoryManagementService(db).stats(user.user_id)


@router.get("/settings", response_model=MemorySettingsOut)
async def get_memory_settings(
    user: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await MemoryManagementService(db).get_settings(user.user_id)


@router.put("/settings", response_model=MemorySettingsOut)
async def update_memory_settings(
    payload: MemorySettingsUpdate,
    user: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await MemoryManagementService(db).update_settings(
        user.user_id,
        read_enabled=payload.read_enabled,
        write_enabled=payload.write_enabled,
        share_user=payload.share_user,
        share_workspace=payload.share_workspace,
    )


@router.get("/conflicts", response_model=list[MemoryDetailOut])
async def list_memory_conflicts(
    limit: int = Query(default=100, ge=1, le=500),
    user: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await MemoryManagementService(db).list_conflicts(user, limit=limit)


@router.post("/consolidate", response_model=MemoryConsolidationRunOut)
async def request_memory_consolidation(
    payload: MemoryConsolidateRequest,
    user: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await MemoryManagementService(db).request_consolidation(
        user,
        scope=payload.scope,
        agent_id=payload.agent_id,
        workspace_id=payload.workspace_id,
    )


@router.get("/consolidation-runs", response_model=list[MemoryConsolidationRunOut])
async def list_consolidation_runs(
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    user: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await MemoryManagementService(db).list_consolidation_runs(
        user, offset=offset, limit=limit
    )


@router.get(
    "/consolidation-runs/{run_id}", response_model=MemoryConsolidationRunOut
)
async def get_consolidation_run(
    run_id: str,
    user: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await MemoryManagementService(db).get_consolidation_run(user, run_id)


@router.get("/{memory_id}", response_model=MemoryDetailOut)
async def get_memory(
    memory_id: str,
    user: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await MemoryManagementService(db).get_memory_detail(user, memory_id)


@router.get("/{memory_id}/versions", response_model=list[MemoryVersionOut])
async def list_memory_versions(
    memory_id: str,
    limit: int = Query(default=100, ge=1, le=200),
    user: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await MemoryManagementService(db).list_versions(
        user, memory_id, limit=limit
    )


@router.get("/{memory_id}/sources", response_model=list[MemorySourceOut])
async def list_memory_sources(
    memory_id: str,
    limit: int = Query(default=100, ge=1, le=200),
    user: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await MemoryManagementService(db).list_sources(
        user, memory_id, limit=limit
    )


@router.post("/{memory_id}/archive", response_model=MemoryOut)
async def archive_memory(
    memory_id: str,
    user: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await MemoryManagementService(db).archive_memory(user, memory_id)


@router.post("/{memory_id}/resolve", response_model=MemoryOut)
async def resolve_memory_conflict(
    memory_id: str,
    payload: MemoryResolveRequest,
    user: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await MemoryManagementService(db).resolve_conflict(
        user,
        memory_id,
        resolution=payload.resolution,
        supersedes=payload.supersedes,
        merged_content=payload.merged_content,
    )


@router.patch("/{memory_id}", response_model=MemoryOut)
async def update_memory(
    memory_id: str,
    payload: MemoryUpdate,
    user: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await MemoryManagementService(db).update_memory(
        user,
        memory_id,
        content=payload.content,
        kind=payload.kind,
        confidence=payload.confidence,
        scope=payload.scope,
        workspace_id=payload.workspace_id,
        agent_id=payload.agent_id,
        confirm_scope=payload.confirm_scope,
        expected_revision=payload.expected_revision,
    )


@router.delete("/{memory_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_memory(
    memory_id: str,
    user: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await MemoryManagementService(db).delete_memory(user, memory_id)


@router.delete("", status_code=status.HTTP_204_NO_CONTENT)
async def clear_memories(
    query: str | None = Query(default=None),
    kind: str | None = Query(default=None),
    scope: MemoryScope | None = Query(default=None),
    workspace_id: str | None = Query(default=None),
    agent_id: str | None = Query(default=None),
    user: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await MemoryManagementService(db).clear_memories(
        user,
        query=query,
        kind=kind,
        scope=scope,
        workspace_id=workspace_id,
        agent_id=agent_id,
    )


# ---------------------------------------------------------------------------
# Admin endpoints; registered by the aggregator in api/v1/router.py
# ---------------------------------------------------------------------------


@admin_router.get("/stats", response_model=AdminMemoryStats)
async def admin_memory_stats(
    user: UserContext = Depends(require_memory_admin_read),
    db: AsyncSession = Depends(get_db),
):
    return await MemoryManagementService(db).admin_stats()


@admin_router.get("/users", response_model=list[AdminMemoryUser])
async def admin_memory_users(
    limit: int = Query(default=200, ge=1, le=500),
    user: UserContext = Depends(require_memory_admin_read),
    db: AsyncSession = Depends(get_db),
):
    return await MemoryManagementService(db).admin_users(limit=limit)


@admin_router.get(
    "/{user_id}/consolidation-runs",
    response_model=list[MemoryConsolidationRunOut],
)
async def admin_consolidation_runs(
    user_id: str,
    limit: int = Query(default=100, ge=1, le=500),
    user: UserContext = Depends(require_memory_admin_read),
    db: AsyncSession = Depends(get_db),
):
    return await MemoryManagementService(db).admin_list_consolidation_runs(
        user_id, limit=limit
    )


@admin_router.get("/{user_id}", response_model=list[MemoryOut])
async def admin_read_memories(
    user_id: str,
    request: Request,
    purpose: str = Query(default=""),
    user: UserContext = Depends(require_memory_admin_read),
    db: AsyncSession = Depends(get_db),
):
    reason = purpose.strip()
    if not reason:
        raise ValidationError("purpose is required for admin memory reads")
    memories = await MemoryManagementService(db).admin_list(user_id)
    await AuditService(db).record(
        actor_id=user.user_id,
        actor_username=user.username,
        action="memory.admin.read",
        resource_type="user_memory",
        resource_id=user_id,
        status_code=200,
        ip_address=request.client.host if request.client else None,
        request_id=request_id_var.get(),
        details={"purpose": reason},
    )
    return memories


@admin_router.patch("/{user_id}/{memory_id}", response_model=MemoryOut)
async def admin_update_memory(
    user_id: str,
    memory_id: str,
    payload: MemoryUpdate,
    request: Request,
    purpose: str = Query(default=""),
    user: UserContext = Depends(require_memory_admin_write),
    db: AsyncSession = Depends(get_db),
):
    reason = purpose.strip()
    if not reason:
        raise ValidationError("purpose is required for admin memory writes")
    memory = await MemoryManagementService(db).admin_update_memory(
        user_id,
        memory_id,
        content=payload.content,
        kind=payload.kind,
        confidence=payload.confidence,
        expected_revision=payload.expected_revision,
    )
    await AuditService(db).record(
        actor_id=user.user_id,
        actor_username=user.username,
        action="memory.admin.write",
        resource_type="user_memory",
        resource_id=user_id,
        status_code=200,
        ip_address=request.client.host if request.client else None,
        request_id=request_id_var.get(),
        details={"purpose": reason, "memory_id": memory_id},
    )
    return memory


@admin_router.delete(
    "/{user_id}/{memory_id}", status_code=status.HTTP_204_NO_CONTENT
)
async def admin_delete_memory(
    user_id: str,
    memory_id: str,
    request: Request,
    user: UserContext = Depends(require_memory_admin_write),
    db: AsyncSession = Depends(get_db),
):
    await MemoryManagementService(db).admin_delete_memory(user_id, memory_id)
    await AuditService(db).record(
        actor_id=user.user_id,
        actor_username=user.username,
        action="memory.admin.delete",
        resource_type="user_memory",
        resource_id=user_id,
        status_code=204,
        ip_address=request.client.host if request.client else None,
        request_id=request_id_var.get(),
        details={"memory_id": memory_id},
    )


__all__ = [
    "MEMORY_ADMIN_READ",
    "MEMORY_ADMIN_WRITE",
    "admin_router",
    "require_memory_admin_read",
    "require_memory_admin_write",
    "router",
]
