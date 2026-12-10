from __future__ import annotations

import json

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.main import app as _app
from app.modules.audit_log.models import AuditLog
from app.modules.memory.models import UserMemory, fingerprint_for
from app.modules.memory.router import admin_router
from app.modules.permission.models import Permission, RolePermission
from app.modules.permission.repository import PermissionRepository
from tests.test_agents import create_user

API = "/api/v1/memories"
ADMIN_API = "/api/v1/admin/memories"


def _registered_paths(routes) -> list[str]:
    paths: list[str] = []
    for route in routes:
        inner = getattr(route, "original_router", None)
        if inner is not None:
            paths.extend(_registered_paths(inner.routes))
        else:
            path = getattr(route, "path", None)
            if path:
                paths.append(path)
    return paths


if not any(
    path.endswith("/admin/memories/stats") for path in _registered_paths(_app.routes)
):
    # W2 owns the api/v1/router.py wiring; mount it here so the surface is testable.
    _app.include_router(admin_router, prefix="/api/v1")


async def _seed_memory(
    db: AsyncSession,
    *,
    user_id: str,
    content: str,
    kind: str = "fact",
    confidence: float = 0.8,
    conversation_id: str | None = None,
    agent_id: str | None = None,
) -> str:
    memory = UserMemory(
        user_id=user_id,
        agent_id=agent_id,
        kind=kind,
        content=content,
        fingerprint=fingerprint_for(content),
        conversation_id=conversation_id,
        confidence=confidence,
    )
    db.add(memory)
    await db.flush()
    await db.commit()
    return memory.id


async def test_list_only_own_memories(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    _, owner, owner_id = await create_user(client, admin)
    _, other, other_id = await create_user(client, admin)
    owner_memory = await _seed_memory(
        db,
        user_id=owner_id,
        content="偏好简洁回答",
        kind="preference",
        confidence=0.9,
        conversation_id="conversation-1",
    )
    await _seed_memory(db, user_id=other_id, content="另一个用户的事实")

    response = await client.get(API, headers=owner)
    assert response.status_code == 200, response.text
    body = response.json()
    assert len(body) == 1
    assert body[0] == {
        "id": owner_memory,
        "kind": "preference",
        "content": "偏好简洁回答",
        "confidence": 0.9,
        "conversation_id": "conversation-1",
        "updated_at": body[0]["updated_at"],
        "scope": "agent",
        "workspace_id": None,
        "agent_id": None,
        "source_agent_id": None,
        "source_session_id": None,
        "status": "active",
        "importance": 0.5,
        "summary": None,
        "revision": 1,
        "created_at": body[0]["created_at"],
    }

    other_response = await client.get(API, headers=other)
    assert other_response.status_code == 200, other_response.text
    assert [item["content"] for item in other_response.json()] == ["另一个用户的事实"]

    anonymous = await client.get(API)
    assert anonymous.status_code == 401, anonymous.text


async def test_search_and_filters(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    _, owner, owner_id = await create_user(client, admin)
    _, _, other_id = await create_user(client, admin)
    await _seed_memory(
        db, user_id=owner_id, content="Python 服务偏好", kind="preference", agent_id="agent-x"
    )
    await _seed_memory(
        db, user_id=owner_id, content="JAVA 构建约定", kind="fact", agent_id="agent-y"
    )
    await _seed_memory(
        db, user_id=owner_id, content="Python 测试约定", kind="fact", agent_id="agent-y"
    )
    await _seed_memory(db, user_id=other_id, content="Python 别人的约定")

    searched = await client.get(API, params={"query": "python"}, headers=owner)
    assert searched.status_code == 200, searched.text
    assert sorted(item["content"] for item in searched.json()) == [
        "Python 服务偏好",
        "Python 测试约定",
    ]

    facts = await client.get(API, params={"kind": "fact"}, headers=owner)
    assert sorted(item["content"] for item in facts.json()) == [
        "JAVA 构建约定",
        "Python 测试约定",
    ]

    agent_x = await client.get(API, params={"agent_id": "agent-x"}, headers=owner)
    assert [item["content"] for item in agent_x.json()] == ["Python 服务偏好"]

    combined = await client.get(
        API, params={"query": "python", "kind": "fact"}, headers=owner
    )
    assert [item["content"] for item in combined.json()] == ["Python 测试约定"]

    limited = await client.get(API, params={"limit": 1}, headers=owner)
    assert len(limited.json()) == 1


async def test_create_update_delete_memory(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    _, headers, _ = await create_user(client, admin)

    created = await client.post(
        API,
        headers=headers,
        json={"content": "喜欢表格呈现", "kind": "preference", "confidence": 0.7},
    )
    assert created.status_code == 201, created.text
    memory = created.json()
    assert memory["content"] == "喜欢表格呈现"
    assert memory["kind"] == "preference"
    assert memory["confidence"] == 0.7
    assert memory["conversation_id"] is None

    duplicate = await client.post(
        API, headers=headers, json={"content": "  喜欢表格呈现  "}
    )
    assert duplicate.status_code == 409, duplicate.text

    short = await client.post(API, headers=headers, json={"content": "ab"})
    assert short.status_code == 422, short.text

    too_long = await client.post(API, headers=headers, json={"content": "长" * 301})
    assert too_long.status_code == 422, too_long.text

    bad_kind = await client.post(
        API, headers=headers, json={"content": "有效的内容", "kind": "bogus"}
    )
    assert bad_kind.status_code == 422, bad_kind.text

    updated = await client.patch(
        f"{API}/{memory['id']}",
        headers=headers,
        json={"content": "偏好折线图", "kind": "goal", "confidence": 0.9},
    )
    assert updated.status_code == 200, updated.text
    body = updated.json()
    assert body["content"] == "偏好折线图"
    assert body["kind"] == "goal"
    assert body["confidence"] == 0.9

    stats = await client.get(f"{API}/stats", headers=headers)
    assert stats.status_code == 200, stats.text
    assert stats.json()["total"] == 1
    assert stats.json()["by_kind"] == {"goal": 1}

    deleted = await client.delete(f"{API}/{memory['id']}", headers=headers)
    assert deleted.status_code == 204, deleted.text
    assert (await client.get(API, headers=headers)).json() == []


async def test_update_conflicts_and_cross_user_is_404(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    _, owner, owner_id = await create_user(client, admin)
    _, other, _ = await create_user(client, admin)
    first_id = await _seed_memory(db, user_id=owner_id, content="事实一")
    second_id = await _seed_memory(db, user_id=owner_id, content="事实二")

    clash = await client.patch(
        f"{API}/{second_id}", headers=owner, json={"content": "事实一"}
    )
    assert clash.status_code == 409, clash.text

    denied = await client.patch(
        f"{API}/{first_id}", headers=other, json={"content": "被改的内容"}
    )
    assert denied.status_code == 404, denied.text

    unchanged = await client.get(API, headers=owner)
    assert sorted(item["content"] for item in unchanged.json()) == ["事实一", "事实二"]


async def test_clear_only_own_memories(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    _, owner, owner_id = await create_user(client, admin)
    _, other, other_id = await create_user(client, admin)
    await _seed_memory(db, user_id=owner_id, content="事实一")
    await _seed_memory(db, user_id=owner_id, content="事实二")
    await _seed_memory(db, user_id=other_id, content="保留的事实")

    cleared = await client.delete(API, headers=owner)
    assert cleared.status_code == 204, cleared.text
    assert (await client.get(API, headers=owner)).json() == []
    other_body = (await client.get(API, headers=other)).json()
    assert [item["content"] for item in other_body] == ["保留的事实"]


async def test_clear_with_filters(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    _, headers, user_id = await create_user(client, admin)
    await _seed_memory(db, user_id=user_id, content="保留偏好", kind="preference")
    await _seed_memory(db, user_id=user_id, content="删除事实", kind="fact")

    by_kind = await client.delete(API, params={"kind": "fact"}, headers=headers)
    assert by_kind.status_code == 204, by_kind.text
    remaining = (await client.get(API, headers=headers)).json()
    assert [item["content"] for item in remaining] == ["保留偏好"]

    by_query = await client.delete(API, params={"query": "偏好"}, headers=headers)
    assert by_query.status_code == 204, by_query.text
    assert (await client.get(API, headers=headers)).json() == []


async def test_conflicts_are_listed_deletable_and_cleared(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    _, headers, user_id = await create_user(client, admin)
    active_id = await _seed_memory(db, user_id=user_id, content="保留的正常记忆")
    conflict_id = await _seed_memory(db, user_id=user_id, content="等待确认的冲突记忆")
    conflict = await db.get(UserMemory, conflict_id)
    conflict.status = "conflicted"
    await db.commit()

    listed = (await client.get(API, headers=headers)).json()
    assert {item["id"]: item["status"] for item in listed} == {
        active_id: "active",
        conflict_id: "conflicted",
    }

    only_conflicts = await client.get(
        API, params={"status": "conflicted"}, headers=headers
    )
    assert only_conflicts.status_code == 200, only_conflicts.text
    assert [item["id"] for item in only_conflicts.json()] == [conflict_id]

    bad_status = await client.get(API, params={"status": "bogus"}, headers=headers)
    assert bad_status.status_code == 422, bad_status.text

    removed = await client.delete(f"{API}/{conflict_id}", headers=headers)
    assert removed.status_code == 204, removed.text
    assert (await client.get(f"{API}/conflicts", headers=headers)).json() == []

    second_id = await _seed_memory(db, user_id=user_id, content="另一个冲突记忆")
    second = await db.get(UserMemory, second_id)
    second.status = "conflicted"
    await db.commit()

    cleared = await client.delete(API, headers=headers)
    assert cleared.status_code == 204, cleared.text
    assert (await client.get(API, headers=headers)).json() == []
    assert (await client.get(f"{API}/conflicts", headers=headers)).json() == []


async def test_empty_state(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    _, headers, _ = await create_user(client, admin)
    assert (await client.get(API, headers=headers)).json() == []
    assert (await client.delete(API, headers=headers)).status_code == 204
    assert (await client.get(API, headers=headers)).json() == []


async def test_delete_unknown_memory_is_404(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    _, headers, _ = await create_user(client, admin)
    response = await client.delete(f"{API}/no-such-memory", headers=headers)
    assert response.status_code == 404, response.text


async def test_stats_and_settings_switches(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    _, headers, user_id = await create_user(client, admin)

    empty = await client.get(f"{API}/stats", headers=headers)
    assert empty.status_code == 200, empty.text
    assert empty.json() == {
        "total": 0,
        "by_kind": {},
        "by_scope": {},
        "last_updated_at": None,
        "read_enabled": True,
        "write_enabled": True,
        "share_user": False,
        "share_workspace": False,
    }

    defaults = await client.get(f"{API}/settings", headers=headers)
    assert defaults.status_code == 200, defaults.text
    assert defaults.json()["read_enabled"] is True
    assert defaults.json()["write_enabled"] is True

    toggled = await client.put(
        f"{API}/settings",
        headers=headers,
        json={"read_enabled": False, "write_enabled": False},
    )
    assert toggled.status_code == 200, toggled.text
    assert toggled.json()["read_enabled"] is False
    assert toggled.json()["write_enabled"] is False
    assert toggled.json()["updated_at"] is not None

    stored = await client.get(f"{API}/settings", headers=headers)
    assert stored.json()["read_enabled"] is False

    await _seed_memory(db, user_id=user_id, content="统计用事实", kind="preference")
    stats = await client.get(f"{API}/stats", headers=headers)
    body = stats.json()
    assert body["total"] == 1
    assert body["by_kind"] == {"preference": 1}
    assert body["last_updated_at"] is not None
    assert body["read_enabled"] is False
    assert body["write_enabled"] is False

    admin_stats = await client.get(f"{ADMIN_API}/stats", headers=admin)
    assert admin_stats.status_code == 200, admin_stats.text
    assert admin_stats.json()["disabled_read"] >= 1
    assert admin_stats.json()["disabled_write"] >= 1


async def test_admin_memory_access_and_audit(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    username, owner, owner_id = await create_user(client, admin)
    memory_id = await _seed_memory(db, user_id=owner_id, content="管理员可见的事实")

    denied = await client.get(f"{ADMIN_API}/stats", headers=owner)
    assert denied.status_code == 403, denied.text

    denied_users = await client.get(f"{ADMIN_API}/users", headers=owner)
    assert denied_users.status_code == 403, denied_users.text

    stats = await client.get(f"{ADMIN_API}/stats", headers=admin)
    assert stats.status_code == 200, stats.text
    assert stats.json()["total_memories"] >= 1

    users = await client.get(
        f"{ADMIN_API}/users", params={"limit": 500}, headers=admin
    )
    assert users.status_code == 200, users.text
    record = next(item for item in users.json() if item["user_id"] == owner_id)
    assert record["username"] == username
    assert record["total"] == 1
    assert record["by_kind"] == {"fact": 1}

    missing_purpose = await client.get(f"{ADMIN_API}/{owner_id}", headers=admin)
    assert missing_purpose.status_code == 422, missing_purpose.text

    read = await client.get(
        f"{ADMIN_API}/{owner_id}", params={"purpose": "compliance"}, headers=admin
    )
    assert read.status_code == 200, read.text
    assert [item["content"] for item in read.json()] == ["管理员可见的事实"]

    await db.rollback()
    audit = await db.scalar(
        select(AuditLog)
        .where(
            AuditLog.action == "memory.admin.read",
            AuditLog.resource_id == owner_id,
        )
        .order_by(AuditLog.created_at.desc())
    )
    assert audit is not None
    assert audit.actor_id
    assert audit.details == {"purpose": "compliance"}
    assert "管理员可见的事实" not in json.dumps(audit.details, ensure_ascii=False)

    # A platform superuser does not bypass the independent cross-user write
    # permission: the admin fixture is a superuser and is refused here.
    denied_delete = await client.delete(
        f"{ADMIN_API}/{owner_id}/{memory_id}", headers=admin
    )
    assert denied_delete.status_code == 403, denied_delete.text
    assert (await client.get(API, headers=owner)).json() != []

    # Granting the code on the admin role (never a default) enables the write.
    repo = PermissionRepository(db)
    admin_role = await repo.get_role_by_name("admin")
    assert admin_role is not None
    write_all = await db.scalar(
        select(Permission).where(Permission.code == "memory:write_all")
    )
    assert write_all is not None
    db.add(RolePermission(role_id=admin_role.id, permission_id=write_all.id))
    await db.commit()

    deleted = await client.delete(
        f"{ADMIN_API}/{owner_id}/{memory_id}", headers=admin
    )
    assert deleted.status_code == 204, deleted.text
    assert (await client.get(API, headers=owner)).json() == []

    await db.rollback()
    delete_audit = await db.scalar(
        select(AuditLog).where(
            AuditLog.action == "memory.admin.delete",
            AuditLog.resource_id == owner_id,
        )
    )
    assert delete_audit is not None
