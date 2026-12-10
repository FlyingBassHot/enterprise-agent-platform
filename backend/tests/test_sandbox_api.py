from __future__ import annotations

import shutil
import uuid

import pytest
from httpx import AsyncClient

from app.api.dependencies import get_current_user
from app.core.config import get_settings
from app.core.contracts import UserContext
from app.core.exceptions import ToolError
from app.main import app
from app.modules.tool.builtin import sandbox
from app.modules.tool.registry import native_registry

API = "/api/v1"
SANDBOX_RUN = f"{API}/sandbox/run"

SANDBOX_OK = {
    "stdout": "",
    "stderr": "",
    "exit_code": 0,
    "duration_ms": 0,
    "timed_out": False,
    "truncated": False,
}


async def _create_user(
    client: AsyncClient, admin: dict[str, str]
) -> tuple[str, dict[str, str]]:
    username = f"canvas_user_{uuid.uuid4().hex[:8]}"
    created = await client.post(
        f"{API}/users",
        headers=admin,
        json={
            "username": username,
            "password": "user-pass-123",
            "role_names": ["user"],
        },
    )
    assert created.status_code == 201, created.text
    login = await client.post(
        f"{API}/auth/login",
        json={"username": username, "password": "user-pass-123"},
    )
    assert login.status_code == 200, login.text
    return created.json()["id"], {
        "Authorization": f"Bearer {login.json()['access_token']}"
    }


async def _sandbox_tool_id(client: AsyncClient, admin: dict[str, str]) -> str:
    response = await client.get(f"{API}/tools", headers=admin)
    assert response.status_code == 200, response.text
    for item in response.json():
        if item["name"] == sandbox.SANDBOX_TOOL_NAME:
            return item["id"]
    raise AssertionError(f"{sandbox.SANDBOX_TOOL_NAME} is not registered")


async def test_sandbox_run_forwards_to_handler(
    client: AsyncClient,
    admin: dict[str, str],
) -> None:
    captured: dict[str, object] = {}

    async def fake_run(arguments, ctx):
        captured["arguments"] = arguments
        captured["tool_name"] = ctx.tool_name
        captured["username"] = ctx.user.username
        return {
            "stdout": "42\n",
            "stderr": "",
            "exit_code": 0,
            "duration_ms": 12,
            "timed_out": False,
            "truncated": False,
        }

    entry = native_registry.get(sandbox.SANDBOX_TOOL_NAME)
    assert entry is not None
    native_registry.register(entry.descriptor, fake_run)
    try:
        response = await client.post(
            SANDBOX_RUN,
            headers=admin,
            json={"code": "print(6 * 7)", "language": "python", "timeout_seconds": 5},
        )
    finally:
        native_registry.register(entry.descriptor, entry.handler)

    assert response.status_code == 200, response.text
    assert response.json() == {
        "stdout": "42\n",
        "stderr": "",
        "exit_code": 0,
        "duration_ms": 12,
        "timed_out": False,
        "truncated": False,
    }
    assert captured["arguments"] == {
        "code": "print(6 * 7)",
        "language": "python",
        "timeout_seconds": 5,
    }
    assert captured["tool_name"] == sandbox.SANDBOX_TOOL_NAME
    assert captured["username"] == "admin"


async def test_sandbox_run_maps_tool_error(
    client: AsyncClient,
    admin: dict[str, str],
) -> None:
    async def fail(arguments, ctx):
        raise ToolError("Docker is unavailable")

    entry = native_registry.get(sandbox.SANDBOX_TOOL_NAME)
    assert entry is not None
    native_registry.register(entry.descriptor, fail)
    try:
        response = await client.post(
            SANDBOX_RUN,
            headers=admin,
            json={"code": "print(1)"},
        )
    finally:
        native_registry.register(entry.descriptor, entry.handler)

    assert response.status_code == 502, response.text
    body = response.json()
    assert body["code"] == "tool_error"
    assert "Docker is unavailable" in body["message"]


async def test_sandbox_run_allows_any_authenticated_user(
    client: AsyncClient,
    admin: dict[str, str],
) -> None:
    async def fake_run(arguments, ctx):
        return dict(SANDBOX_OK)

    entry = native_registry.get(sandbox.SANDBOX_TOOL_NAME)
    assert entry is not None
    native_registry.register(entry.descriptor, fake_run)
    try:
        _, user = await _create_user(client, admin)

        # An ordinary user no longer needs tools:execute: the sandbox runs.
        response = await client.post(
            SANDBOX_RUN,
            headers=user,
            json={"code": "print(1)"},
        )
        assert response.status_code == 200, response.text

        anonymous = await client.post(SANDBOX_RUN, json={"code": "print(1)"})
        assert anonymous.status_code == 401, anonymous.text

        # An authenticated principal with no permissions at all is still allowed.
        app.dependency_overrides[get_current_user] = lambda: UserContext(
            user_id="sandbox-no-permissions",
            username="sandbox-no-permissions",
            roles=["user"],
            permissions=set(),
        )
        try:
            allowed = await client.post(
                SANDBOX_RUN,
                headers=user,
                json={"code": "print(1)"},
            )
        finally:
            app.dependency_overrides.pop(get_current_user, None)
        assert allowed.status_code == 200, allowed.text
    finally:
        native_registry.register(entry.descriptor, entry.handler)


async def test_sandbox_run_denied_user_gets_403(
    client: AsyncClient,
    admin: dict[str, str],
) -> None:
    async def fake_run(arguments, ctx):
        return dict(SANDBOX_OK)

    entry = native_registry.get(sandbox.SANDBOX_TOOL_NAME)
    assert entry is not None
    native_registry.register(entry.descriptor, fake_run)
    try:
        user_id, user = await _create_user(client, admin)
        tool_id = await _sandbox_tool_id(client, admin)

        denied = await client.put(
            f"{API}/tools/{tool_id}/denials",
            headers=admin,
            json={"user_ids": [user_id]},
        )
        assert denied.status_code == 200, denied.text

        response = await client.post(
            SANDBOX_RUN,
            headers=user,
            json={"code": "print(1)"},
        )
        assert response.status_code == 403, response.text
        assert response.json()["code"] == "permission_denied"

        # The denial is per user: the administrator still runs the tool.
        admin_response = await client.post(
            SANDBOX_RUN,
            headers=admin,
            json={"code": "print(1)"},
        )
        assert admin_response.status_code == 200, admin_response.text
    finally:
        native_registry.register(entry.descriptor, entry.handler)


async def test_sandbox_run_validates_code(
    client: AsyncClient,
    admin: dict[str, str],
) -> None:
    response = await client.post(
        SANDBOX_RUN,
        headers=admin,
        json={"code": "", "language": "python"},
    )

    assert response.status_code == 422, response.text


async def test_sandbox_run_real_docker_smoke(
    client: AsyncClient,
    admin: dict[str, str],
) -> None:
    settings = get_settings()
    if not settings.sandbox_enabled:
        pytest.skip("sandbox is disabled")
    if shutil.which("docker") is None:
        pytest.skip("docker is not installed")
    image = settings.sandbox_image
    probe = None
    try:
        probe = await sandbox._docker(["image", "inspect", image], timeout=5)
    except (FileNotFoundError, OSError):
        pytest.skip("docker is not reachable")
    if probe is None or probe.timed_out or probe.exit_code != 0:
        pytest.skip(f"sandbox image {image!r} is not available")

    response = await client.post(
        SANDBOX_RUN,
        headers=admin,
        json={"code": "print(6 * 7)", "language": "python", "timeout_seconds": 10},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["exit_code"] == 0
    assert body["stdout"].strip() == "42"
    assert body["timed_out"] is False
