"""User-facing read/delete access to the authenticated user's own memories."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import NotFoundError
from app.modules.memory.models import UserMemory


class MemoryManagementService:
    """Every operation is scoped by ``user_id``; cross-user access is a 404."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def list_memories(
        self, user_id: str, *, limit: int = 200
    ) -> Sequence[UserMemory]:
        result = await self.db.scalars(
            select(UserMemory)
            .where(UserMemory.user_id == user_id)
            .order_by(UserMemory.updated_at.desc())
            .limit(limit)
        )
        return result.all()

    async def delete_memory(self, user_id: str, memory_id: str) -> None:
        memory = await self.db.scalar(
            select(UserMemory).where(
                UserMemory.id == memory_id,
                UserMemory.user_id == user_id,
            )
        )
        if memory is None:
            raise NotFoundError("Memory not found")
        await self.db.delete(memory)
        await self.db.commit()

    async def clear_memories(self, user_id: str) -> None:
        await self.db.execute(delete(UserMemory).where(UserMemory.user_id == user_id))
        await self.db.commit()


__all__ = ["MemoryManagementService"]
