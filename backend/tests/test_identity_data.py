from __future__ import annotations

import uuid

from httpx import AsyncClient

API = "/api/v1"


def _name(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


async def test_role_permission_changes_apply_to_existing_users(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    suffix = uuid.uuid4().hex[:8]
    role_name = f"data-role-{suffix}"
    username = f"data-user-{suffix}"
    password = "data-pass-123"

    role = await client.post(
        f"{API}/roles",
        headers=admin,
        json={
            "name": role_name,
            "description": "read prompts",
            "permission_codes": ["prompts:read"],
        },
    )
    assert role.status_code == 201, role.text
    assert role.json()["permissions"] == ["prompts:read"]

    duplicate = await client.post(
        f"{API}/roles",
        headers=admin,
        json={"name": role_name, "permission_codes": []},
    )
    assert duplicate.status_code == 409, duplicate.text

    unknown = await client.post(
        f"{API}/roles",
        headers=admin,
        json={"name": _name("bad-role"), "permission_codes": ["not:a-permission"]},
    )
    assert unknown.status_code == 422, unknown.text

    user = await client.post(
        f"{API}/users",
        headers=admin,
        json={
            "username": username,
            "password": password,
            "role_names": [role_name],
        },
    )
    assert user.status_code == 201, user.text
    user_id = user.json()["id"]
    assert user.json()["permissions"] == ["prompts:read"]

    login = await client.post(
        f"{API}/auth/login", json={"username": username, "password": password}
    )
    assert login.status_code == 200, login.text
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    assert (await client.get(f"{API}/prompts", headers=headers)).status_code == 200
    denied = await client.post(
        f"{API}/prompts", headers=headers, json={"name": _name("denied-prompt")}
    )
    assert denied.status_code == 403, denied.text

    updated_role = await client.patch(
        f"{API}/roles/{role.json()['id']}",
        headers=admin,
        json={"description": "read and write prompts", "permission_codes": ["prompts:read", "prompts:write"]},
    )
    assert updated_role.status_code == 200, updated_role.text
    assert set(updated_role.json()["permissions"]) == {"prompts:read", "prompts:write"}

    # Permissions are resolved from stored data on each request; the old token
    # must observe the role change without re-login.
    me = await client.get(f"{API}/auth/me", headers=headers)
    assert me.status_code == 200
    assert "prompts:write" in me.json()["permissions"]
    prompt_name = _name("allowed-prompt")
    allowed = await client.post(
        f"{API}/prompts", headers=headers, json={"name": prompt_name}
    )
    assert allowed.status_code == 201, allowed.text

    # The same live lookup must revoke access after the role is reduced.
    reduced = await client.patch(
        f"{API}/roles/{role.json()['id']}",
        headers=admin,
        json={"permission_codes": ["prompts:read"]},
    )
    assert reduced.status_code == 200, reduced.text
    revoked = await client.post(
        f"{API}/prompts", headers=headers, json={"name": _name("revoked-prompt")}
    )
    assert revoked.status_code == 403, revoked.text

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
        json={"username": username, "password": old_password, "role_names": ["viewer"]},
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

    bad_role = await client.patch(
        f"{API}/users/{user_id}", headers=admin, json={"role_names": ["missing-role"]}
    )
    assert bad_role.status_code == 422, bad_role.text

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
    response = await client.patch(
        f"{API}/roles/{admin_role['id']}",
        headers=admin,
        json={"permission_codes": ["agents:read"]},
    )
    assert response.status_code == 422, response.text
