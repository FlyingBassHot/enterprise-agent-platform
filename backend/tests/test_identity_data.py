from __future__ import annotations

import uuid

from httpx import AsyncClient

API = "/api/v1"


def _name(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


async def test_fixed_roles_and_user_permission_lookup(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    """Only admin/user exist, and /auth/me resolves permissions from that role."""

    roles = await client.get(f"{API}/roles", headers=admin)
    assert roles.status_code == 200, roles.text
    by_name = {row["name"]: row for row in roles.json()}
    assert set(by_name) == {"admin", "user"}
    assert by_name["admin"]["is_system"] is True
    assert by_name["user"]["is_system"] is True
    assert "knowledge:read_all" in by_name["admin"]["permissions"]
    assert "knowledge:write_all" not in by_name["admin"]["permissions"]
    assert set(by_name["user"]["permissions"]) == {
        "executions:read",
        "executions:write",
        "approvals:read",
        "approvals:write",
        "knowledge:read",
        "knowledge:write",
    }

    username = f"data-user-{uuid.uuid4().hex[:8]}"
    password = "data-pass-123"
    user = await client.post(
        f"{API}/users",
        headers=admin,
        json={"username": username, "password": password, "role_names": ["user"]},
    )
    assert user.status_code == 201, user.text
    user_id = user.json()["id"]
    assert set(user.json()["permissions"]) == set(by_name["user"]["permissions"])

    login = await client.post(
        f"{API}/auth/login", json={"username": username, "password": password}
    )
    assert login.status_code == 200, login.text
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    me = await client.get(f"{API}/auth/me", headers=headers)
    assert me.status_code == 200
    assert set(me.json()["permissions"]) == set(by_name["user"]["permissions"])

    # The user role carries no prompt/model management rights.
    assert (await client.get(f"{API}/prompts", headers=headers)).status_code == 403
    denied = await client.post(
        f"{API}/prompts", headers=headers, json={"name": _name("denied-prompt")}
    )
    assert denied.status_code == 403, denied.text

    disabled = await client.patch(
        f"{API}/users/{user_id}", headers=admin, json={"is_active": False}
    )
    assert disabled.status_code == 200, disabled.text
    assert disabled.json()["is_active"] is False
    assert (
        await client.post(
            f"{API}/auth/login", json={"username": username, "password": password}
        )
    ).status_code == 401


async def test_user_password_and_role_updates_are_persistent(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    suffix = uuid.uuid4().hex[:8]
    username = f"data-update-{suffix}"
    old_password = "old-pass-123"
    new_password = "new-pass-456"

    created = await client.post(
        f"{API}/users",
        headers=admin,
        json={"username": username, "password": old_password, "role_names": ["user"]},
    )
    assert created.status_code == 201, created.text
    user_id = created.json()["id"]

    updated = await client.patch(
        f"{API}/users/{user_id}",
        headers=admin,
        json={"display_name": "Updated Name", "password": new_password},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["display_name"] == "Updated Name"
    assert (
        await client.post(
            f"{API}/auth/login", json={"username": username, "password": old_password}
        )
    ).status_code == 401
    assert (
        await client.post(
            f"{API}/auth/login", json={"username": username, "password": new_password}
        )
    ).status_code == 200

    promoted = await client.patch(
        f"{API}/users/{user_id}", headers=admin, json={"role_names": ["admin"]}
    )
    assert promoted.status_code == 200, promoted.text
    assert "knowledge:read_all" in promoted.json()["permissions"]
    demoted = await client.patch(
        f"{API}/users/{user_id}", headers=admin, json={"role_names": ["user"]}
    )
    assert demoted.status_code == 200, demoted.text
    assert "knowledge:read_all" not in demoted.json()["permissions"]

    bad_role = await client.patch(
        f"{API}/users/{user_id}", headers=admin, json={"role_names": ["missing-role"]}
    )
    assert bad_role.status_code == 422, bad_role.text

    # Keep a second administrator so self-deactivation reaches the self guard.
    other_admin = await client.post(
        f"{API}/users",
        headers=admin,
        json={
            "username": f"data-admin-{suffix}",
            "password": "admin-pass-123",
            "role_names": ["admin"],
        },
    )
    assert other_admin.status_code == 201, other_admin.text

    me = await client.get(f"{API}/auth/me", headers=admin)
    assert me.status_code == 200
    no_self_deactivate = await client.patch(
        f"{API}/users/{me.json()['id']}",
        headers=admin,
        json={"is_active": False},
    )
    assert no_self_deactivate.status_code == 403, no_self_deactivate.text


async def test_admin_role_permissions_cannot_be_reduced(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    roles = await client.get(f"{API}/roles", headers=admin)
    assert roles.status_code == 200
    admin_role = next(item for item in roles.json() if item["name"] == "admin")
    assert admin_role["is_system"] is True
    assert "knowledge:read_all" in admin_role["permissions"]
    assert "knowledge:write_all" not in admin_role["permissions"]
    # Role mutation is gone: system roles are seeded, not editable.
    response = await client.patch(
        f"{API}/roles/{admin_role['id']}",
        headers=admin,
        json={"permission_codes": ["agents:read"]},
    )
    assert response.status_code == 404, response.text
