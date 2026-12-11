from __future__ import annotations

import uuid

from httpx import AsyncClient, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.memory.models import UserMemory
from app.modules.permission.models import Permission, RolePermission
from app.modules.permission.repository import PermissionRepository
from tests.test_agents import create_user

API = "/api/v1/memories"
ADMIN_API = "/api/v1/admin/memories"
ROOTS = "/api/v1/file-roots"
GRANTS = "/api/v1/permissions/grant"


async def _create_root(client: AsyncClient, admin: dict[str, str]) -> dict:
    response = await client.post(
        ROOTS,
        headers=admin,
        json={"name": f"scope-root-{uuid.uuid4().hex[:8]}", "description": "scope test"},
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _grant_read(
    client: AsyncClient,
    admin: dict[str, str],
    *,
    root_id: str,
    user_id: str,
) -> None:
    response = await client.post(
        GRANTS,
        headers=admin,
        json={
            "resource_type": "file_root",
            "resource_id": root_id,
            "subject_type": "user",
            "subject_id": user_id,
            "actions": ["read"],
        },
    )
    assert response.status_code == 201, response.text


async def _share(
    client: AsyncClient,
    headers: dict[str, str],
    *,
    user: bool | None = None,
    workspace: bool | None = None,
) -> dict:
    payload: dict[str, bool] = {}
    if user is not None:
        payload["share_user"] = user
    if workspace is not None:
        payload["share_workspace"] = workspace
    response = await client.put(f"{API}/settings", headers=headers, json=payload)
    assert response.status_code == 200, response.text
    return response.json()


async def _create(
    client: AsyncClient, headers: dict[str, str], **payload
) -> Response:
    body = {"content": f"记忆-{uuid.uuid4().hex[:8]}", **payload}
    response = await client.post(API, headers=headers, json=body)
    return response


async def _row(db: AsyncSession, memory_id: str) -> UserMemory | None:
    await db.rollback()
    # A clean instance already in the identity map is not refreshed by a
    # rollback, so expire it to make every read observe committed writes.
    db.expire_all()
    return await db.get(UserMemory, memory_id)


async def _grant_memory_write_all(db: AsyncSession) -> None:
    """Store the explicit cross-user write grant the admin role never implies."""

    role = await PermissionRepository(db).get_role_by_name("admin")
    assert role is not None
    permission = await db.scalar(select(Permission).where(Permission.code == "memory:write_all"))
    assert permission is not None
    db.add(RolePermission(role_id=role.id, permission_id=permission.id))
    await db.commit()


async def test_legacy_list_is_active_and_soft_delete_blocks_resurrection(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    _, headers, user_id = await create_user(client, admin)
    root = await _create_root(client, admin)
    await _grant_read(client, admin, root_id=root["id"], user_id=user_id)
    await _share(client, headers, user=True, workspace=True)

    agent_row = await _create(client, headers, content="旧客户端记忆", agent_id="agent-legacy")
    assert agent_row.status_code == 201, agent_row.text
    assert agent_row.json()["scope"] == "agent"
    assert agent_row.json()["status"] == "active"
    assert agent_row.json()["revision"] == 1

    user_row = await _create(
        client,
        headers,
        content="用户级记忆",
        scope="user",
        confirm_scope=True,
    )
    assert user_row.status_code == 201, user_row.text
    assert user_row.json()["scope"] == "user"
    assert user_row.json()["agent_id"] is None

    workspace_row = await _create(
        client,
        headers,
        content="工作区记忆",
        scope="workspace",
        workspace_id=root["id"],
        confirm_scope=True,
    )
    assert workspace_row.status_code == 201, workspace_row.text
    assert workspace_row.json()["workspace_id"] == root["id"]

    # No scope parameter keeps the legacy "all active rows" contract.
    legacy = await client.get(API, headers=headers)
    assert legacy.status_code == 200, legacy.text
    assert {item["content"] for item in legacy.json()} == {
        "旧客户端记忆",
        "用户级记忆",
        "工作区记忆",
    }

    deleted = await client.delete(
        f"{API}/{agent_row.json()['id']}", headers=headers
    )
    assert deleted.status_code == 204, deleted.text
    assert (await client.get(API, headers=headers)).status_code == 200
    assert {
        item["content"] for item in (await client.get(API, headers=headers)).json()
    } == {"用户级记忆", "工作区记忆"}

    stored = await _row(db, agent_row.json()["id"])
    assert stored is not None
    assert stored.status == "deleted"

    # The soft-deleted row keeps its dedupe key, so a late re-extraction cannot
    # bring the same statement back.
    resurrect = await _create(client, headers, content="旧客户端记忆", agent_id="agent-legacy")
    assert resurrect.status_code == 409, resurrect.text

    stats = await client.get(f"{API}/stats", headers=headers)
    assert stats.status_code == 200, stats.text
    body = stats.json()
    assert body["total"] == 2
    assert body["by_scope"] == {"user": 1, "workspace": 1}
    assert body["share_user"] is True
    assert body["share_workspace"] is True


async def test_user_scope_sharing_confirmation_and_patch_transitions(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    _, headers, _ = await create_user(client, admin)
    _, other_headers, _ = await create_user(client, admin)

    disabled = await _create(
        client,
        headers,
        content="未开启共享",
        scope="user",
        confirm_scope=True,
    )
    assert disabled.status_code == 403, disabled.text

    without_confirm = await _create(client, headers, content="缺少确认", scope="user")
    assert without_confirm.status_code in {403, 422}, without_confirm.text

    await _share(client, headers, user=True)
    without_confirm = await _create(client, headers, content="缺少确认", scope="user")
    assert without_confirm.status_code == 422, without_confirm.text

    created = await _create(
        client,
        headers,
        content="共享的用户偏好",
        scope="user",
        confirm_scope=True,
    )
    assert created.status_code == 201, created.text
    memory = created.json()

    listed = await client.get(API, params={"scope": "user"}, headers=headers)
    assert listed.status_code == 200, listed.text
    assert [item["id"] for item in listed.json()] == [memory["id"]]

    # Other users never see this row, even when they also share user memory.
    await _share(client, other_headers, user=True)
    other = await client.get(API, params={"scope": "user"}, headers=other_headers)
    assert other.status_code == 200, other.text
    assert other.json() == []

    # Narrowing user -> agent needs an explicit agent id but no confirmation.
    narrowed = await client.patch(
        f"{API}/{memory['id']}", headers=headers, json={"agent_id": "agent-narrow"}
    )
    assert narrowed.status_code == 200, narrowed.text
    assert narrowed.json()["scope"] == "agent"
    assert narrowed.json()["agent_id"] == "agent-narrow"
    assert narrowed.json()["revision"] == 2

    # Widening agent -> user again requires confirmation.
    widened = await client.patch(
        f"{API}/{memory['id']}", headers=headers, json={"scope": "user"}
    )
    assert widened.status_code == 422, widened.text
    widened = await client.patch(
        f"{API}/{memory['id']}",
        headers=headers,
        json={"scope": "user", "confirm_scope": True},
    )
    assert widened.status_code == 200, widened.text
    assert widened.json()["scope"] == "user"
    assert widened.json()["agent_id"] is None
    assert widened.json()["revision"] == 3

    # Turning the share off hides (not deletes) user-scoped rows.
    await _share(client, headers, user=False)
    hidden = await client.get(API, params={"scope": "user"}, headers=headers)
    assert hidden.status_code == 200, hidden.text
    assert hidden.json() == []


async def test_workspace_scope_requires_share_and_file_root_acl(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    _, headers, user_id = await create_user(client, admin)
    _, outsider_headers, _ = await create_user(client, admin)
    root = await _create_root(client, admin)
    await _grant_read(client, admin, root_id=root["id"], user_id=user_id)

    await _share(client, headers, workspace=True)
    await _share(client, outsider_headers, workspace=True)

    disabled = await _create(
        client,
        outsider_headers,
        content="越权工作区记忆",
        scope="workspace",
        workspace_id=root["id"],
        confirm_scope=True,
    )
    assert disabled.status_code in {403, 404}, disabled.text

    no_confirm = await _create(
        client,
        headers,
        content="缺确认工作区",
        scope="workspace",
        workspace_id=root["id"],
    )
    assert no_confirm.status_code == 422, no_confirm.text

    created = await _create(
        client,
        headers,
        content="有权限的工作区记忆",
        scope="workspace",
        workspace_id=root["id"],
        confirm_scope=True,
    )
    assert created.status_code == 201, created.text
    memory = created.json()
    assert memory["scope"] == "workspace"
    assert memory["workspace_id"] == root["id"]
    assert memory["agent_id"] is None

    listed = await client.get(
        API,
        params={"scope": "workspace", "workspace_id": root["id"]},
        headers=headers,
    )
    assert listed.status_code == 200, listed.text
    assert [item["id"] for item in listed.json()] == [memory["id"]]

    denied = await client.get(
        API,
        params={"scope": "workspace", "workspace_id": root["id"]},
        headers=outsider_headers,
    )
    assert denied.status_code in {403, 404}, denied.text

    # Widening workspace -> user needs share_user plus confirmation.
    widen = await client.patch(
        f"{API}/{memory['id']}", headers=headers, json={"scope": "user"}
    )
    assert widen.status_code == 422, widen.text
    await _share(client, headers, user=True)
    widen = await client.patch(
        f"{API}/{memory['id']}",
        headers=headers,
        json={"scope": "user", "confirm_scope": True},
    )
    assert widen.status_code == 200, widen.text
    assert widen.json()["scope"] == "user"
    assert widen.json()["workspace_id"] is None

    stored = await _row(db, memory["id"])
    assert stored is not None
    assert stored.scope == "user"
    assert stored.scope_key == "user"
    assert stored.revision == 2


async def test_clear_by_scope_soft_deletes_and_admin_stats_by_scope(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    _, headers, user_id = await create_user(client, admin)
    await _share(client, headers, user=True)

    agent = await _create(client, headers, content="保留的 Agent 记忆", agent_id="agent-a")
    user = await _create(
        client, headers, content="清空的用户记忆", scope="user", confirm_scope=True
    )
    assert agent.status_code == 201, agent.text
    assert user.status_code == 201, user.text

    cleared = await client.delete(API, params={"scope": "user"}, headers=headers)
    assert cleared.status_code == 204, cleared.text
    remaining = await client.get(API, headers=headers)
    assert [item["content"] for item in remaining.json()] == ["保留的 Agent 记忆"]

    stored = await _row(db, user.json()["id"])
    assert stored is not None
    assert stored.status == "deleted"
    assert stored.revision == 2

    admin_stats = await client.get(f"{ADMIN_API}/stats", headers=admin)
    assert admin_stats.status_code == 200, admin_stats.text
    body = admin_stats.json()
    assert body["by_scope"].get("agent", 0) >= 1
    assert "deleted" not in body["by_scope"]

    # Admin reads stay purpose-gated and audited without content.
    missing = await client.get(f"{ADMIN_API}/{user_id}", headers=admin)
    assert missing.status_code == 422, missing.text
    read = await client.get(
        f"{ADMIN_API}/{user_id}", params={"purpose": "scope audit"}, headers=admin
    )
    assert read.status_code == 200, read.text
    assert [item["content"] for item in read.json()] == ["保留的 Agent 记忆"]

    # Admin delete is a soft delete too, but the admin role alone is not a
    # cross-user write grant: without one the row stays untouched.
    admin_delete = f"{ADMIN_API}/{user_id}/{agent.json()['id']}"
    denied = await client.delete(admin_delete, headers=admin)
    assert denied.status_code == 403, denied.text
    untouched = await _row(db, agent.json()["id"])
    assert untouched is not None
    assert untouched.status == "active"
    assert untouched.content == "保留的 Agent 记忆"

    await _grant_memory_write_all(db)

    deleted = await client.delete(admin_delete, headers=admin)
    assert deleted.status_code == 204, deleted.text
    stored_agent = await _row(db, agent.json()["id"])
    assert stored_agent is not None
    assert stored_agent.status == "deleted"
    assert (await client.get(API, headers=headers)).json() == []
