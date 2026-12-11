"""Memory admin permissions: registry, seeding, guards and runtime isolation."""

from __future__ import annotations

import pytest
from httpx import AsyncClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.contracts import UserContext
from app.core.exceptions import PermissionDeniedError
from app.modules.memory.management_service import MemoryManagementService
from app.modules.memory.models import UserMemory, fingerprint_for
from app.modules.memory.router import (
    require_memory_admin_read,
    require_memory_admin_write,
)
from app.modules.memory.service import MemoryService
from app.modules.permission.models import Permission, RolePermission
from app.modules.permission.repository import PermissionRepository
from app.modules.permission.service import (
    ADMIN_DENIED_PERMISSIONS,
    PermissionService,
    role_permissions,
)
from tests.test_agents import create_user

ADMIN_API = "/api/v1/admin/memories"


def _admin_context(
    user_id: str = "admin-user", *, grant: set[str] | None = None
) -> UserContext:
    permissions = role_permissions("admin") | (grant or set())
    return UserContext(
        user_id=user_id,
        username="admin-user",
        roles=["admin"],
        permissions=permissions,
        role="admin",
        # A role-based admin that is not the platform superuser: exactly the
        # principal the independent write permission is meant to gate.
        is_superuser=False,
    )


async def _seed_memory(
    db: AsyncSession, *, user_id: str, content: str, kind: str = "fact"
) -> str:
    memory = UserMemory(
        user_id=user_id,
        kind=kind,
        content=content,
        fingerprint=fingerprint_for(content),
        confidence=0.8,
    )
    db.add(memory)
    await db.flush()
    await db.commit()
    return memory.id


async def test_memory_codes_are_registered_with_read_all_as_admin_default() -> None:
    admin_permissions = role_permissions("admin")
    assert "memory:read_all" in admin_permissions
    assert "memory:write_all" not in admin_permissions
    assert "memory:read_all" not in role_permissions("user")
    assert "memory:write_all" not in role_permissions("user")
    assert {"knowledge:write_all", "memory:write_all"} == ADMIN_DENIED_PERMISSIONS


async def test_seed_writes_memory_codes_and_repairs_existing_database(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    me = await client.get("/api/v1/auth/me", headers=admin)
    assert me.status_code == 200, me.text
    runtime_permissions = set(me.json()["permissions"])
    assert "memory:read_all" in runtime_permissions
    assert "memory:write_all" not in runtime_permissions

    repo = PermissionRepository(db)
    admin_role = await repo.get_role_by_name("admin")
    assert admin_role is not None
    codes = set(await repo.role_permission_codes(admin_role.id))
    assert "memory:read_all" in codes
    assert "memory:write_all" not in codes

    stored = set(
        (
            await db.scalars(
                select(Permission.code).where(
                    Permission.code.in_(("memory:read_all", "memory:write_all"))
                )
            )
        ).all()
    )
    assert stored == {"memory:read_all", "memory:write_all"}

    # Simulate a database seeded before the codes existed: drop the permission
    # row (and its role links) plus the admin read link, then re-run seeding.
    write_all = await db.scalar(
        select(Permission).where(Permission.code == "memory:write_all")
    )
    read_all = await db.scalar(
        select(Permission).where(Permission.code == "memory:read_all")
    )
    assert write_all is not None and read_all is not None
    await db.execute(
        delete(RolePermission).where(RolePermission.permission_id == write_all.id)
    )
    await db.execute(
        delete(RolePermission).where(
            RolePermission.role_id == admin_role.id,
            RolePermission.permission_id == read_all.id,
        )
    )
    await db.execute(delete(Permission).where(Permission.id == write_all.id))
    await db.commit()

    await PermissionService(db).ensure_seed()

    assert (
        await db.scalar(select(Permission).where(Permission.code == "memory:write_all"))
        is not None
    )
    repaired = set(await PermissionRepository(db).role_permission_codes(admin_role.id))
    assert "memory:read_all" in repaired
    assert "memory:write_all" not in repaired


async def test_admin_default_reads_cross_user_memory(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    _, _, owner_id = await create_user(client, admin)
    await _seed_memory(db, user_id=owner_id, content="管理员默认可见的事实")

    response = await client.get(
        f"{ADMIN_API}/{owner_id}", params={"purpose": "compliance"}, headers=admin
    )
    assert response.status_code == 200, response.text
    assert [item["content"] for item in response.json()] == ["管理员默认可见的事实"]


async def test_admin_without_write_all_is_denied_cross_user_write() -> None:
    context = _admin_context()

    assert await require_memory_admin_read(context) is context
    with pytest.raises(PermissionDeniedError):
        await require_memory_admin_write(context)


async def test_superuser_without_write_all_is_denied_cross_user_write() -> None:
    # The legacy superuser flag is not a cross-user write grant.
    context = _admin_context().model_copy(update={"is_superuser": True})

    assert await require_memory_admin_read(context) is context
    with pytest.raises(PermissionDeniedError):
        await require_memory_admin_write(context)


async def test_explicit_grant_survives_ensure_seed_without_widening_defaults(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    repo = PermissionRepository(db)
    admin_role = await repo.get_role_by_name("admin")
    assert admin_role is not None
    assert "memory:write_all" not in set(await repo.role_permission_codes(admin_role.id))

    write_all = await db.scalar(
        select(Permission).where(Permission.code == "memory:write_all")
    )
    assert write_all is not None
    db.add(RolePermission(role_id=admin_role.id, permission_id=write_all.id))
    await db.commit()

    await PermissionService(db).ensure_seed()
    await PermissionService(db).ensure_seed()

    codes = set(await repo.role_permission_codes(admin_role.id))
    assert "memory:write_all" in codes
    assert "memory:read_all" in codes
    # Only the granted code survives; the other gated code stays absent.
    assert "knowledge:write_all" not in codes

    me = await client.get("/api/v1/auth/me", headers=admin)
    assert me.status_code == 200, me.text
    # Runtime authority (what request guards read) honours the stored grant even
    # though the code-owned default set does not contain it.
    context = await PermissionService(db).load_context(me.json()["id"])
    assert context.is_superuser is True
    assert context.has("memory:write_all")


async def test_ensure_seed_drops_removed_codes_and_keeps_defaults(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    repo = PermissionRepository(db)
    admin_role = await repo.get_role_by_name("admin")
    assert admin_role is not None
    # A permission row that is no longer part of the code-owned catalogue must
    # not be resurrected or preserved through its role link.
    retired = Permission(code="memory:write_all_retired", name="retired", resource_type="memory")
    db.add(retired)
    await db.flush()
    db.add(RolePermission(role_id=admin_role.id, permission_id=retired.id))
    await db.commit()

    await PermissionService(db).ensure_seed()

    assert (
        await db.scalar(
            select(Permission).where(Permission.code == "memory:write_all_retired")
        )
        is None
    )
    codes = set(await repo.role_permission_codes(admin_role.id))
    assert "memory:write_all_retired" not in codes
    assert "memory:write_all" not in codes
    assert "memory:read_all" in codes


async def test_explicit_memory_write_all_grant_unlocks_cross_user_write() -> None:
    context = _admin_context(grant={"memory:write_all"})

    assert await require_memory_admin_write(context) is context


async def test_user_role_is_denied_admin_memory_surfaces() -> None:
    context = UserContext(
        user_id="plain-user",
        username="plain-user",
        roles=["user"],
        permissions=role_permissions("user"),
        role="user",
        is_superuser=False,
    )
    with pytest.raises(PermissionDeniedError):
        await require_memory_admin_read(context)
    with pytest.raises(PermissionDeniedError):
        await require_memory_admin_write(context)


async def test_agent_runtime_memory_stays_user_scoped_despite_read_all(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    me = await client.get("/api/v1/auth/me", headers=admin)
    admin_id = me.json()["id"]
    _, _, other_id = await create_user(client, admin)
    await _seed_memory(db, user_id=admin_id, content="管理员自己的记忆")
    await _seed_memory(db, user_id=other_id, content="其他用户私有记忆")

    admin_context = _admin_context(admin_id, grant={"memory:read_all"})

    # The management list is always owner-scoped, even for an admin with the
    # cross-user read permission; the admin surface is the only cross-user path.
    listed = await MemoryManagementService(db).list_memories(admin_context)
    assert [memory.content for memory in listed] == ["管理员自己的记忆"]

    # Agent runtime reads take an explicit user id and never consult admin
    # permissions, so administrative read grants cannot leak another user's rows.
    runtime = MemoryService()
    own_hits = await runtime.retrieve_items(admin_id, None, "私有记忆")
    assert "管理员自己的记忆" in {hit.content for hit in own_hits}
    assert "其他用户私有记忆" not in {hit.content for hit in own_hits}

    cross_user = await MemoryManagementService(db).admin_list(other_id)
    assert [memory.content for memory in cross_user] == ["其他用户私有记忆"]
