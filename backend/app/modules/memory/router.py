"""Long-term memory API: user CRUD/switches plus the superuser admin surface."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import get_current_user, require_superuser
from app.core.contracts import UserContext
from app.core.exceptions import ValidationError
from app.core.logging import request_id_var
from app.infrastructure.database.session import get_db
from app.modules.audit_log.service import AuditService
from app.modules.memory.management_service import MemoryManagementService
from app.modules.memory.schemas import (
    AdminMemoryStats,
    AdminMemoryUser,
    MemoryCreate,
    MemoryOut,
    MemoryScope,
    MemorySettingsOut,
    MemorySettingsUpdate,
    MemoryStats,
    MemoryUpdate,
)

router = APIRouter(prefix="/memories", tags=["memories"])
admin_router = APIRouter(prefix="/admin/memories", tags=["admin-memories"])


@router.get("", response_model=list[MemoryOut])
async def list_memories(
    query: str | None = Query(default=None),
    kind: str | None = Query(default=None),
    scope: MemoryScope | None = Query(default=None),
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
# Admin (superuser) endpoints; registered by the aggregator in api/v1/router.py
# ---------------------------------------------------------------------------


@admin_router.get("/stats", response_model=AdminMemoryStats)
async def admin_memory_stats(
    user: UserContext = Depends(require_superuser),
    db: AsyncSession = Depends(get_db),
):
    return await MemoryManagementService(db).admin_stats()


@admin_router.get("/users", response_model=list[AdminMemoryUser])
async def admin_memory_users(
    limit: int = Query(default=200, ge=1, le=500),
    user: UserContext = Depends(require_superuser),
    db: AsyncSession = Depends(get_db),
):
    return await MemoryManagementService(db).admin_users(limit=limit)


@admin_router.get("/{user_id}", response_model=list[MemoryOut])
async def admin_read_memories(
    user_id: str,
    request: Request,
    purpose: str = Query(default=""),
    user: UserContext = Depends(require_superuser),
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


@admin_router.delete(
    "/{user_id}/{memory_id}", status_code=status.HTTP_204_NO_CONTENT
)
async def admin_delete_memory(
    user_id: str,
    memory_id: str,
    request: Request,
    user: UserContext = Depends(require_superuser),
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


__all__ = ["admin_router", "router"]
