from __future__ import annotations

from httpx import AsyncClient


async def test_bootstrap_login_and_me(client: AsyncClient) -> None:
    from tests.conftest import admin_headers

    headers = await admin_headers(client)
    response = await client.get("/api/v1/auth/me", headers=headers)
    assert response.status_code == 200
    body = response.json()
    assert body["username"] == "admin"
    assert body["is_superuser"] is True
    assert body["role"] == "admin"
    assert body["roles"] == ["admin"]
    assert body["status"] == "active"
    assert "users:manage" in body["permissions"]
    assert "agents:read" in body["permissions"]
    assert "knowledge:write_all" not in body["permissions"]


async def test_user_management_and_rbac(client: AsyncClient, admin: dict[str, str]) -> None:
    response = await client.post(
        "/api/v1/users",
        headers=admin,
        json={
            "username": "member1",
            "password": "member-pass-123",
            "display_name": "Member",
        },
    )
    assert response.status_code == 201, response.text
    created = response.json()
    assert created["roles"] == ["user"]
    assert created["role"] == "user"
    assert created["status"] == "active"
    assert created["is_superuser"] is False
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

    login = await client.post(
        "/api/v1/auth/login",
        json={"username": "member1", "password": "member-pass-123"},
    )
    assert login.status_code == 200
    member_headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    forbidden = await client.post(
        "/api/v1/users",
        headers=member_headers,
        json={"username": "member2", "password": "member-pass-123"},
    )
    assert forbidden.status_code == 403
    assert forbidden.json()["code"] == "permission_denied"

    allowed = await client.get("/api/v1/executions", headers=member_headers)
    assert allowed.status_code == 200


async def test_wrong_password(client: AsyncClient, admin: dict[str, str]) -> None:
    response = await client.post(
        "/api/v1/auth/login", json={"username": "admin", "password": "wrong-password"}
    )
    assert response.status_code == 401


async def test_role_mutation_routes_are_gone(client: AsyncClient, admin: dict[str, str]) -> None:
    create_role = await client.post(
        "/api/v1/roles",
        headers=admin,
        json={"name": "custom", "permission_codes": ["users:manage"]},
    )
    assert create_role.status_code == 405

    update_role = await client.patch(
        "/api/v1/roles/whatever", headers=admin, json={"permission_codes": []}
    )
    assert update_role.status_code == 404

    roles = await client.get("/api/v1/roles", headers=admin)
    assert roles.status_code == 200
    assert {role["name"] for role in roles.json()} == {"admin", "user"}


async def test_legacy_and_multi_roles_are_rejected(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    legacy = await client.post(
        "/api/v1/users",
        headers=admin,
        json={"username": "legacy-role", "password": "member-pass-123", "role_names": ["developer"]},
    )
    assert legacy.status_code == 422, legacy.text

    multi = await client.post(
        "/api/v1/users",
        headers=admin,
        json={"username": "multi-role", "password": "member-pass-123", "role_names": ["admin", "user"]},
    )
    assert multi.status_code == 422, multi.text

    conflict = await client.post(
        "/api/v1/users",
        headers=admin,
        json={"username": "conflict-role", "password": "member-pass-123", "role": "user", "role_names": ["admin"]},
    )
    assert conflict.status_code == 422, conflict.text

    invalid = await client.post(
        "/api/v1/users",
        headers=admin,
        json={"username": "invalid-role", "password": "member-pass-123", "role": "superuser"},
    )
    assert invalid.status_code == 422, invalid.text


async def test_member_cannot_promote_themselves(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    created = await client.post(
        "/api/v1/users",
        headers=admin,
        json={"username": "self-promote", "password": "member-pass-123"},
    )
    assert created.status_code == 201, created.text
    login = await client.post(
        "/api/v1/auth/login",
        json={"username": "self-promote", "password": "member-pass-123"},
    )
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    escalate = await client.patch(
        f"/api/v1/users/{created.json()['id']}", headers=headers, json={"role": "admin"}
    )
    assert escalate.status_code == 403, escalate.text
    assert escalate.json()["code"] == "permission_denied"
