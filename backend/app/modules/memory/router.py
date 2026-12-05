"""Read/delete endpoints for the authenticated user's own long-term memory."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import get_current_user
from app.core.contracts import UserContext
from app.infrastructure.database.session import get_db
from app.modules.memory.management_service import MemoryManagementService
from app.modules.memory.schemas import MemoryOut

router = APIRouter(prefix="/memories", tags=["memories"])


@router.get("", response_model=list[MemoryOut])
async def list_memories(
    user: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await MemoryManagementService(db).list_memories(user.user_id)


@router.delete("/{memory_id}", status_code=204)
async def delete_memory(
    memory_id: str,
    user: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await MemoryManagementService(db).delete_memory(user.user_id, memory_id)


@router.delete("", status_code=204)
async def clear_memories(
    user: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await MemoryManagementService(db).clear_memories(user.user_id)


__all__ = ["router"]
