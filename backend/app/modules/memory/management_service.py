"""User-facing management of the authenticated user's long-term memories.

Every user-scoped operation filters by ``user_id``; touching another user's
memory is a 404. ``admin_*`` methods are only exposed through the superuser
admin router and are audited there.

Reads/writes are scope-aware: ``agent`` memories are private to one agent,
``workspace`` memories bind a ``FileRoot.id`` and require that root's read ACL,
and ``user`` memories are only shared while ``share_user`` is on. Soft deletes
keep the row so a late extraction cannot resurrect deleted content.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.contracts import UserContext
from app.core.exceptions import (
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from app.modules.memory.models import (
    MEMORY_KINDS,
    MEMORY_SCOPES,
    UserMemory,
    UserMemorySettings,
    fingerprint_for,
    scope_key_for,
)
from app.modules.permission.models import User
from app.modules.permission.service import PermissionService
from app.modules.workspace.models import FileRoot

_MAX_LIMIT = 500

# Breadth order: moving to a wider audience needs explicit confirmation.
_SCOPE_RANK = {"agent": 0, "workspace": 1, "user": 2}


def _bounded_limit(limit: int) -> int:
    return min(max(int(limit), 1), _MAX_LIMIT)


def _bounded_offset(offset: int) -> int:
    return max(int(offset), 0)


def _validate_content(content: str) -> str:
    text_value = " ".join(str(content or "").split())
    if not 3 <= len(text_value) <= 300:
        raise ValidationError("Memory content must be 3..300 characters")
    return text_value


def _validate_kind(kind: str) -> str:
    resolved = str(kind or "").strip().lower()
    if resolved not in MEMORY_KINDS:
        raise ValidationError(f"Memory kind must be one of {sorted(MEMORY_KINDS)}")
    return resolved


def _validate_confidence(confidence: float) -> float:
    try:
        value = float(confidence)
    except (TypeError, ValueError):
        raise ValidationError("Memory confidence must be a number") from None
    if not 0.0 <= value <= 1.0:
        raise ValidationError("Memory confidence must be between 0 and 1")
    return value


def _validate_scope(scope: str) -> str:
    resolved = str(scope or "").strip().lower()
    if resolved not in MEMORY_SCOPES:
        raise ValidationError(f"Memory scope must be one of {sorted(MEMORY_SCOPES)}")
    return resolved


def _content_filter(query: str):
    escaped = (
        str(query).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    )
    return UserMemory.content.ilike(f"%{escaped}%", escape="\\")


class MemoryManagementService:
    """Every operation is scoped by ``user_id``; cross-user access is a 404."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self._workspace_cache: dict[str, bool] = {}

    # ------------------------------------------------------------------
    # User-scoped CRUD
    # ------------------------------------------------------------------

    async def list_memories(
        self,
        actor: UserContext,
        *,
        query: str | None = None,
        kind: str | None = None,
        agent_id: str | None = None,
        scope: str | None = None,
        workspace_id: str | None = None,
        offset: int = 0,
        limit: int = 200,
    ) -> Sequence[UserMemory]:
        statement = select(UserMemory).where(
            UserMemory.user_id == actor.user_id,
            UserMemory.status == "active",
        )
        if query:
            statement = statement.where(_content_filter(query))
        if kind:
            statement = statement.where(UserMemory.kind == kind)
        if agent_id is not None:
            statement = statement.where(UserMemory.agent_id == agent_id)
        if scope is not None:
            resolved = _validate_scope(scope)
            statement = statement.where(UserMemory.scope == resolved)
            if resolved == "user":
                settings = await self.get_settings(actor.user_id)
                if not settings.share_user:
                    return []
            elif resolved == "workspace":
                settings = await self.get_settings(actor.user_id)
                if not settings.share_workspace:
                    return []
                if workspace_id:
                    await self._require_workspace(actor, workspace_id)
                    statement = statement.where(UserMemory.workspace_id == workspace_id)
                else:
                    allowed = await self._accessible_workspace_ids(actor)
                    if not allowed:
                        return []
                    statement = statement.where(UserMemory.workspace_id.in_(allowed))
        elif workspace_id is not None:
            await self._require_workspace(actor, workspace_id)
            statement = statement.where(UserMemory.workspace_id == workspace_id)
        statement = (
            statement.order_by(
                UserMemory.updated_at.desc(), UserMemory.created_at.desc()
            )
            .offset(_bounded_offset(offset))
            .limit(_bounded_limit(limit))
        )
        return (await self.db.scalars(statement)).all()

    async def create_memory(
        self,
        actor: UserContext,
        *,
        content: str,
        kind: str = "fact",
        confidence: float = 0.6,
        agent_id: str | None = None,
        conversation_id: str | None = None,
        scope: str | None = None,
        workspace_id: str | None = None,
        confirm_scope: bool = False,
    ) -> UserMemory:
        normalized = _validate_content(content)
        resolved_kind = _validate_kind(kind)
        score = _validate_confidence(confidence)
        explicit_scope = scope is not None
        resolved_scope = _validate_scope(scope) if explicit_scope else "agent"

        target_agent_id: str | None = None
        target_workspace_id: str | None = None
        if resolved_scope == "agent":
            if explicit_scope and not agent_id:
                raise ValidationError("agent_id is required for agent-scoped memories")
            if workspace_id is not None:
                raise ValidationError("workspace_id is only valid for workspace scope")
            target_agent_id = agent_id
        elif resolved_scope == "user":
            if workspace_id is not None:
                raise ValidationError("workspace_id is only valid for workspace scope")
            settings = await self.get_settings(actor.user_id)
            if not settings.share_user:
                raise PermissionDeniedError("User memory sharing is disabled")
            if not confirm_scope:
                raise ValidationError("confirm_scope is required for user scope")
        else:
            if not workspace_id:
                raise ValidationError("workspace_id is required for workspace scope")
            settings = await self.get_settings(actor.user_id)
            if not settings.share_workspace:
                raise PermissionDeniedError("Workspace memory sharing is disabled")
            if not confirm_scope:
                raise ValidationError("confirm_scope is required for workspace scope")
            await self._require_workspace(actor, workspace_id)
            target_workspace_id = workspace_id

        fingerprint = fingerprint_for(normalized)
        dedupe_key = scope_key_for(
            resolved_scope, target_workspace_id, target_agent_id
        )
        existing = await self._fingerprint_owner(
            actor.user_id, dedupe_key, fingerprint, exclude_id=None
        )
        if existing is not None:
            raise ConflictError("Memory content already exists in this scope")
        memory = UserMemory(
            user_id=actor.user_id,
            agent_id=target_agent_id,
            scope=resolved_scope,
            workspace_id=target_workspace_id,
            scope_key=dedupe_key,
            source_agent_id=agent_id,
            source_session_id=conversation_id,
            status="active",
            importance=score,
            revision=1,
            kind=resolved_kind,
            content=normalized,
            fingerprint=fingerprint,
            conversation_id=conversation_id,
            confidence=score,
        )
        self.db.add(memory)
        try:
            await self.db.commit()
        except IntegrityError:
            await self.db.rollback()
            raise ConflictError("Memory content already exists in this scope") from None
        await self.db.refresh(memory)
        return memory

    async def update_memory(
        self,
        actor: UserContext,
        memory_id: str,
        *,
        content: str | None = None,
        kind: str | None = None,
        confidence: float | None = None,
        scope: str | None = None,
        workspace_id: str | None = None,
        agent_id: str | None = None,
        confirm_scope: bool = False,
    ) -> UserMemory:
        memory = await self._own_memory(actor.user_id, memory_id)
        current_scope = memory.scope or "agent"

        if scope is not None:
            target_scope = _validate_scope(scope)
        elif workspace_id is not None:
            target_scope = "workspace"
        elif agent_id is not None and current_scope != "agent":
            target_scope = "agent"
        else:
            target_scope = current_scope

        target_workspace_id: str | None = None
        target_agent_id: str | None = None
        if target_scope == "workspace":
            if agent_id is not None:
                raise ValidationError("agent_id is only valid for agent scope")
            target_workspace_id = workspace_id or (
                memory.workspace_id if current_scope == "workspace" else None
            )
            if not target_workspace_id:
                raise ValidationError("workspace_id is required for workspace scope")
            await self._require_workspace(actor, target_workspace_id)
        elif target_scope == "user":
            if workspace_id is not None:
                raise ValidationError("workspace_id is only valid for workspace scope")
            if agent_id is not None:
                raise ValidationError("agent_id is only valid for agent scope")
        else:
            if workspace_id is not None:
                raise ValidationError("workspace_id is only valid for workspace scope")
            target_agent_id = agent_id or (
                memory.agent_id if current_scope == "agent" else None
            )
            requires_agent = target_scope != current_scope or scope == "agent"
            if not target_agent_id and requires_agent:
                raise ValidationError("agent_id is required for agent scope")

        widening = (
            target_scope != current_scope
            and _SCOPE_RANK[target_scope] > _SCOPE_RANK.get(current_scope, 0)
        )
        if widening:
            if not confirm_scope:
                raise ValidationError(
                    "confirm_scope is required to widen the memory scope"
                )
            settings = await self.get_settings(actor.user_id)
            if target_scope == "user" and not settings.share_user:
                raise PermissionDeniedError("User memory sharing is disabled")
            if target_scope == "workspace" and not settings.share_workspace:
                raise PermissionDeniedError("Workspace memory sharing is disabled")

        new_fingerprint = memory.fingerprint
        if content is not None:
            normalized = _validate_content(content)
            new_fingerprint = fingerprint_for(normalized)
        new_scope_key = scope_key_for(
            target_scope, target_workspace_id, target_agent_id
        )
        if new_scope_key != memory.scope_key or new_fingerprint != memory.fingerprint:
            clash = await self._fingerprint_owner(
                actor.user_id,
                new_scope_key,
                new_fingerprint,
                exclude_id=memory.id,
            )
            if clash is not None:
                raise ConflictError("Memory content already exists in this scope")

        if content is not None:
            memory.content = _validate_content(content)
            memory.fingerprint = new_fingerprint
        if kind is not None:
            memory.kind = _validate_kind(kind)
        if confidence is not None:
            memory.confidence = _validate_confidence(confidence)
        memory.scope = target_scope
        memory.workspace_id = target_workspace_id
        memory.agent_id = target_agent_id
        memory.scope_key = new_scope_key
        memory.revision = int(memory.revision or 1) + 1
        await self.db.commit()
        await self.db.refresh(memory)
        return memory

    async def delete_memory(self, actor: UserContext, memory_id: str) -> None:
        memory = await self._own_memory(actor.user_id, memory_id)
        memory.status = "deleted"
        memory.revision = int(memory.revision or 1) + 1
        await self.db.commit()

    async def clear_memories(
        self,
        actor: UserContext,
        *,
        query: str | None = None,
        kind: str | None = None,
        scope: str | None = None,
        workspace_id: str | None = None,
        agent_id: str | None = None,
    ) -> None:
        statement = update(UserMemory).where(
            UserMemory.user_id == actor.user_id,
            UserMemory.status == "active",
        )
        if query:
            statement = statement.where(_content_filter(query))
        if kind:
            statement = statement.where(UserMemory.kind == kind)
        if scope is not None:
            statement = statement.where(UserMemory.scope == _validate_scope(scope))
        if workspace_id is not None:
            await self._require_workspace(actor, workspace_id)
            statement = statement.where(UserMemory.workspace_id == workspace_id)
        if agent_id is not None:
            statement = statement.where(UserMemory.agent_id == agent_id)
        statement = statement.values(
            status="deleted", revision=UserMemory.revision + 1
        )
        await self.db.execute(statement)
        await self.db.commit()

    # ------------------------------------------------------------------
    # Stats and switches
    # ------------------------------------------------------------------

    async def stats(self, user_id: str) -> dict[str, Any]:
        by_kind = await self._grouped_count(user_id, UserMemory.kind)
        by_scope = await self._grouped_count(user_id, UserMemory.scope)
        last_updated_at = await self.db.scalar(
            select(func.max(UserMemory.updated_at)).where(
                UserMemory.user_id == user_id,
                UserMemory.status == "active",
            )
        )
        settings = await self.get_settings(user_id)
        return {
            "total": sum(by_kind.values()),
            "by_kind": by_kind,
            "by_scope": by_scope,
            "last_updated_at": last_updated_at,
            "read_enabled": settings.read_enabled,
            "write_enabled": settings.write_enabled,
            "share_user": settings.share_user,
            "share_workspace": settings.share_workspace,
        }

    async def get_settings(self, user_id: str) -> UserMemorySettings:
        row = await self.db.get(UserMemorySettings, user_id)
        if row is not None:
            return row
        return UserMemorySettings(
            user_id=user_id,
            read_enabled=True,
            write_enabled=True,
            share_user=False,
            share_workspace=False,
        )

    async def update_settings(
        self,
        user_id: str,
        *,
        read_enabled: bool | None = None,
        write_enabled: bool | None = None,
        share_user: bool | None = None,
        share_workspace: bool | None = None,
    ) -> UserMemorySettings:
        row = await self.db.get(UserMemorySettings, user_id)
        if row is None:
            row = UserMemorySettings(
                user_id=user_id,
                read_enabled=True if read_enabled is None else read_enabled,
                write_enabled=True if write_enabled is None else write_enabled,
                share_user=False if share_user is None else share_user,
                share_workspace=False if share_workspace is None else share_workspace,
            )
            self.db.add(row)
        else:
            if read_enabled is not None:
                row.read_enabled = read_enabled
            if write_enabled is not None:
                row.write_enabled = write_enabled
            if share_user is not None:
                row.share_user = share_user
            if share_workspace is not None:
                row.share_workspace = share_workspace
        await self.db.commit()
        await self.db.refresh(row)
        return row

    # ------------------------------------------------------------------
    # Admin (superuser) views
    # ------------------------------------------------------------------

    async def admin_stats(self) -> dict[str, Any]:
        active = UserMemory.status == "active"
        total_memories = int(
            await self.db.scalar(
                select(func.count()).select_from(UserMemory).where(active)
            )
            or 0
        )
        users = int(
            await self.db.scalar(
                select(func.count(func.distinct(UserMemory.user_id))).where(active)
            )
            or 0
        )
        kinds = await self.db.execute(
            select(UserMemory.kind, func.count())
            .where(active)
            .group_by(UserMemory.kind)
        )
        by_kind = {kind: int(count) for kind, count in kinds.all()}
        scopes = await self.db.execute(
            select(UserMemory.scope, func.count())
            .where(active)
            .group_by(UserMemory.scope)
        )
        by_scope = {scope: int(count) for scope, count in scopes.all()}
        disabled_read = int(
            await self.db.scalar(
                select(func.count())
                .select_from(UserMemorySettings)
                .where(UserMemorySettings.read_enabled.is_(False))
            )
            or 0
        )
        disabled_write = int(
            await self.db.scalar(
                select(func.count())
                .select_from(UserMemorySettings)
                .where(UserMemorySettings.write_enabled.is_(False))
            )
            or 0
        )
        return {
            "users": users,
            "total_memories": total_memories,
            "by_kind": by_kind,
            "by_scope": by_scope,
            "disabled_read": disabled_read,
            "disabled_write": disabled_write,
        }

    async def admin_users(self, limit: int = 200) -> list[dict[str, Any]]:
        aggregate = (
            select(
                UserMemory.user_id.label("user_id"),
                func.count().label("total"),
                func.max(UserMemory.updated_at).label("updated_at"),
            )
            .where(UserMemory.status == "active")
            .group_by(UserMemory.user_id)
            .order_by(func.max(UserMemory.updated_at).desc())
            .limit(_bounded_limit(limit))
            .subquery()
        )
        rows = await self.db.execute(
            select(
                aggregate.c.user_id,
                aggregate.c.total,
                aggregate.c.updated_at,
                User.username,
                User.display_name,
            ).outerjoin(User, User.id == aggregate.c.user_id)
        )
        records = rows.all()
        kinds: dict[str, dict[str, int]] = defaultdict(dict)
        scopes: dict[str, dict[str, int]] = defaultdict(dict)
        user_ids = [record.user_id for record in records]
        if user_ids:
            kind_rows = await self.db.execute(
                select(UserMemory.user_id, UserMemory.kind, func.count())
                .where(
                    UserMemory.user_id.in_(user_ids),
                    UserMemory.status == "active",
                )
                .group_by(UserMemory.user_id, UserMemory.kind)
            )
            for owner_id, kind, count in kind_rows.all():
                kinds[owner_id][kind] = int(count)
            scope_rows = await self.db.execute(
                select(UserMemory.user_id, UserMemory.scope, func.count())
                .where(
                    UserMemory.user_id.in_(user_ids),
                    UserMemory.status == "active",
                )
                .group_by(UserMemory.user_id, UserMemory.scope)
            )
            for owner_id, scope, count in scope_rows.all():
                scopes[owner_id][scope] = int(count)
        return [
            {
                "user_id": record.user_id,
                "username": record.username,
                "display_name": record.display_name,
                "total": int(record.total),
                "by_kind": kinds.get(record.user_id, {}),
                "by_scope": scopes.get(record.user_id, {}),
                "updated_at": record.updated_at,
            }
            for record in records
        ]

    async def admin_list(self, user_id: str, limit: int = 200) -> list[UserMemory]:
        rows = await self.db.scalars(
            select(UserMemory)
            .where(
                UserMemory.user_id == user_id,
                UserMemory.status == "active",
            )
            .order_by(UserMemory.updated_at.desc())
            .limit(_bounded_limit(limit))
        )
        return list(rows.all())

    async def admin_delete_memory(
        self, user_id: str, memory_id: str
    ) -> None:
        memory = await self.db.scalar(
            select(UserMemory).where(
                UserMemory.id == memory_id,
                UserMemory.user_id == user_id,
                UserMemory.status == "active",
            )
        )
        if memory is None:
            raise NotFoundError("Memory not found")
        memory.status = "deleted"
        memory.revision = int(memory.revision or 1) + 1
        await self.db.commit()

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    async def _own_memory(self, user_id: str, memory_id: str) -> UserMemory:
        memory = await self.db.scalar(
            select(UserMemory).where(
                UserMemory.id == memory_id,
                UserMemory.user_id == user_id,
                UserMemory.status == "active",
            )
        )
        if memory is None:
            raise NotFoundError("Memory not found")
        return memory

    async def _fingerprint_owner(
        self,
        user_id: str,
        scope_key: str,
        fingerprint: str,
        *,
        exclude_id: str | None,
    ) -> str | None:
        statement = select(UserMemory.id).where(
            UserMemory.user_id == user_id,
            UserMemory.scope_key == scope_key,
            UserMemory.fingerprint == fingerprint,
        )
        if exclude_id is not None:
            statement = statement.where(UserMemory.id != exclude_id)
        return await self.db.scalar(statement)

    async def _workspace_allowed(
        self, actor: UserContext, workspace_id: str
    ) -> bool:
        cached = self._workspace_cache.get(workspace_id)
        if cached is not None:
            return cached
        root = await self.db.get(FileRoot, workspace_id)
        allowed = root is not None and await PermissionService(
            self.db
        ).can_access_resource(
            actor,
            resource_type="file_root",
            resource_id=root.id,
            action="read",
            owner_id=root.owner_id,
        )
        self._workspace_cache[workspace_id] = allowed
        return allowed

    async def _require_workspace(
        self, actor: UserContext, workspace_id: str
    ) -> FileRoot:
        root = await self.db.get(FileRoot, workspace_id)
        if root is None:
            raise NotFoundError("Workspace not found")
        if not await self._workspace_allowed(actor, workspace_id):
            raise PermissionDeniedError("No read access to this workspace")
        return root

    async def _accessible_workspace_ids(self, actor: UserContext) -> list[str]:
        rows = await self.db.scalars(
            select(UserMemory.workspace_id)
            .where(
                UserMemory.user_id == actor.user_id,
                UserMemory.status == "active",
                UserMemory.scope == "workspace",
                UserMemory.workspace_id.is_not(None),
            )
            .distinct()
        )
        allowed: list[str] = []
        for workspace_id in rows.all():
            if workspace_id and await self._workspace_allowed(actor, workspace_id):
                allowed.append(workspace_id)
        return allowed

    async def _grouped_count(self, user_id: str, column: Any) -> dict[str, int]:
        rows = await self.db.execute(
            select(column, func.count())
            .where(
                UserMemory.user_id == user_id,
                UserMemory.status == "active",
            )
            .group_by(column)
        )
        return {str(key): int(count) for key, count in rows.all()}


__all__ = ["MemoryManagementService"]
