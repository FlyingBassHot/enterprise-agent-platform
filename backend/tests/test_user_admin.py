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
    assert "executions:read" in created["permissions"]
    assert "executions:write" in created["permissions"]
    assert "approvals:read" in created["permissions"]
    assert "users:manage" not in created["permissions"]

    headers = await login(client, "member-a", "member-pass-123")
    me = await client.get("/api/v1/auth/me", headers=headers)
    assert me.status_code == 200, me.text
    body = me.json()
    assert body["username"] == "member-a"
    assert body["role"] == "user"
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


async def test_non_superuser_manager_cannot_escalate_or_set_quota(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    role = await client.post(
        "/api/v1/roles",
        headers=admin,
        json={
            "name": "user-manager",
            "description": "can manage users",
            "permission_codes": ["users:manage"],
        },
    )
    assert role.status_code == 201, role.text
    created = await create_user(client, admin, "member-manager", role_names=["user-manager"])
    headers = await login(client, "member-manager", "member-pass-123")

    promote = await client.patch(
        f"/api/v1/users/{created['id']}",
        headers=headers,
        json={"role_names": ["admin"]},
    )
    assert promote.status_code == 403, promote.text

    quota = await client.patch(
        f"/api/v1/users/{created['id']}",
        headers=headers,
        json={"storage_quota_bytes": 1024},
    )
    assert quota.status_code == 403, quota.text

    status = await client.patch(
        f"/api/v1/users/{created['id']}", headers=headers, json={"is_active": False}
    )
    assert status.status_code == 403, status.text


async def test_context_role_and_quota(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    created = await create_user(client, admin, "member-context", storage_quota_bytes=4096)
    context = await PermissionService(db).load_context(created["id"])
    assert context.role == "user"
    assert context.storage_quota_bytes == 4096
    assert context.has("executions:read")
    assert not context.has("users:manage")

    me = await client.get("/api/v1/auth/me", headers=admin)
    admin_context = await PermissionService(db).load_context(me.json()["id"])
    assert admin_context.role == "admin"
    assert admin_context.is_superuser is True
