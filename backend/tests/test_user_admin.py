from __future__ import annotations

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.modules.permission.quota import effective_quota_bytes
from app.modules.permission.service import PermissionService


async def create_user(
    client: AsyncClient, admin: dict[str, str], username: str, **overrides
) -> dict:
    payload = {"username": username, "password": "member-pass-123"}
    payload.update(overrides)
    response = await client.post("/api/v1/users", headers=admin, json=payload)
    assert response.status_code == 201, response.text
    return response.json()


async def login(client: AsyncClient, username: str, password: str) -> dict[str, str]:
    response = await client.post(
        "/api/v1/auth/login", json={"username": username, "password": password}
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


async def test_admin_creates_ordinary_user_and_me(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    created = await create_user(client, admin, "member-a")
    assert created["role"] == "user"
    assert created["roles"] == ["user"]
    assert created["status"] == "active"
    assert created["avatar"] == ""
    assert created["storage_quota_bytes"] is None
    assert "password_hash" not in created
    assert "tools:execute" not in created["permissions"]
    assert set(created["permissions"]) == {
        "executions:read",
        "executions:write",
        "approvals:read",
        "approvals:write",
        "knowledge:read",
        "knowledge:write",
    }
    assert "users:manage" not in created["permissions"]
    assert "roles:manage" not in created["permissions"]

    headers = await login(client, "member-a", "member-pass-123")
    me = await client.get("/api/v1/auth/me", headers=headers)
    assert me.status_code == 200, me.text
    body = me.json()
    assert body["username"] == "member-a"
    assert body["role"] == "user"
    assert body["roles"] == ["user"]
    assert body["status"] == "active"
    assert "password_hash" not in body

    forbidden = await client.get("/api/v1/users", headers=headers)
    assert forbidden.status_code == 403
    assert forbidden.json()["code"] == "permission_denied"


async def test_disabled_user_cannot_login(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    created = await create_user(client, admin, "member-disabled")
    disabled = await client.patch(
        f"/api/v1/users/{created['id']}", headers=admin, json={"is_active": False}
    )
    assert disabled.status_code == 200, disabled.text
    assert disabled.json()["status"] == "disabled"

    login_response = await client.post(
        "/api/v1/auth/login",
        json={"username": "member-disabled", "password": "member-pass-123"},
    )
    assert login_response.status_code == 401

    enabled = await client.patch(
        f"/api/v1/users/{created['id']}", headers=admin, json={"is_active": True}
    )
    assert enabled.status_code == 200, enabled.text
    assert enabled.json()["status"] == "active"
    await login(client, "member-disabled", "member-pass-123")


async def test_storage_quota_read_and_write(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    user = await create_user(client, admin, "member-quota")
    default_quota = max(0, int(get_settings().user_storage_quota_mb)) * 1024 * 1024

    other = await create_user(client, admin, "member-quota-default")
    assert await effective_quota_bytes(db, other["id"]) == default_quota

    updated = await client.patch(
        f"/api/v1/users/{user['id']}",
        headers=admin,
        json={"storage_quota_bytes": 123456, "avatar": "avatars/member.png"},
    )
    assert updated.status_code == 200, updated.text
    body = updated.json()
    assert body["storage_quota_bytes"] == 123456
    assert body["avatar"] == "avatars/member.png"

    db.expire_all()
    assert await effective_quota_bytes(db, user["id"]) == 123456

    detail = await client.get(f"/api/v1/users/{user['id']}", headers=admin)
    assert detail.status_code == 200, detail.text
    assert detail.json()["storage_quota_bytes"] == 123456


async def test_member_cannot_change_roles_quota_or_status(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    target = await create_user(client, admin, "member-target")
    actor = await create_user(client, admin, "member-actor")
    headers = await login(client, "member-actor", "member-pass-123")

    promote = await client.patch(
        f"/api/v1/users/{actor['id']}",
        headers=headers,
        json={"role": "admin"},
    )
    assert promote.status_code == 403, promote.text

    quota = await client.patch(
        f"/api/v1/users/{target['id']}",
        headers=headers,
        json={"storage_quota_bytes": 1024},
    )
    assert quota.status_code == 403, quota.text

    status = await client.patch(
        f"/api/v1/users/{target['id']}", headers=headers, json={"is_active": False}
    )
    assert status.status_code == 403, status.text


async def test_admin_creates_second_admin(client: AsyncClient, admin: dict[str, str]) -> None:
    created = await create_user(client, admin, "member-admin", role="admin")
    assert created["role"] == "admin"
    assert created["roles"] == ["admin"]
    assert created["is_superuser"] is True
    assert "users:manage" in created["permissions"]
    assert "roles:manage" in created["permissions"]

    headers = await login(client, "member-admin", "member-pass-123")
    listing = await client.get("/api/v1/users", headers=headers)
    assert listing.status_code == 200, listing.text


async def test_last_active_admin_cannot_be_demoted_or_disabled(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    me = await client.get("/api/v1/auth/me", headers=admin)
    admin_id = me.json()["id"]

    demote = await client.patch(
        f"/api/v1/users/{admin_id}", headers=admin, json={"role": "user"}
    )
    assert demote.status_code == 422, demote.text
    assert demote.json()["code"] == "validation_error"

    disable = await client.patch(
        f"/api/v1/users/{admin_id}", headers=admin, json={"is_active": False}
    )
    assert disable.status_code == 422, disable.text
    assert disable.json()["code"] == "validation_error"

    second = await create_user(client, admin, "member-admin-2", role="admin")
    demoted = await client.patch(
        f"/api/v1/users/{second['id']}", headers=admin, json={"role": "user"}
    )
    assert demoted.status_code == 200, demoted.text
    assert demoted.json()["role"] == "user"
    assert demoted.json()["is_superuser"] is False


async def test_context_role_and_quota(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    created = await create_user(client, admin, "member-context", storage_quota_bytes=4096)
    context = await PermissionService(db).load_context(created["id"])
    assert context.role == "user"
    assert context.roles == ["user"]
    assert context.storage_quota_bytes == 4096
    assert not context.has("tools:execute")
    assert context.has("executions:read")
    assert not context.has("users:manage")

    me = await client.get("/api/v1/auth/me", headers=admin)
    admin_context = await PermissionService(db).load_context(me.json()["id"])
    assert admin_context.role == "admin"
    assert admin_context.roles == ["admin"]
    assert admin_context.is_superuser is True
    assert admin_context.has("users:manage")
    assert not admin_context.has("knowledge:write_all")
