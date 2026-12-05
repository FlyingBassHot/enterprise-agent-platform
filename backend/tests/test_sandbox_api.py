from __future__ import annotations

import shutil
import uuid

import pytest
from httpx import AsyncClient

from app.core.config import get_settings
from app.core.exceptions import ToolError
from app.modules.tool.builtin import sandbox

API = "/api/v1"
SANDBOX_RUN = f"{API}/sandbox/run"


async def _viewer_headers(client: AsyncClient, admin: dict[str, str]) -> dict[str, str]:
    username = f"canvas_viewer_{uuid.uuid4().hex[:8]}"
    created = await client.post(
        f"{API}/users",
        headers=admin,
        json={
            "username": username,
            "password": "viewer-pass-123",
            "role_names": ["viewer"],
        },
    )
    assert created.status_code == 201, created.text
    login = await client.post(
        f"{API}/auth/login",
        json={"username": username, "password": "viewer-pass-123"},
    )
    assert login.status_code == 200, login.text
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


async def test_sandbox_run_forwards_to_handler(
    client: AsyncClient,
    admin: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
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

    monkeypatch.setattr(sandbox, "run_code_tool", fake_run)

    response = await client.post(
        SANDBOX_RUN,
        headers=admin,
        json={"code": "print(6 * 7)", "language": "python", "timeout_seconds": 5},
    )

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
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fail(arguments, ctx):
        raise ToolError("Docker is unavailable")

    monkeypatch.setattr(sandbox, "run_code_tool", fail)

    response = await client.post(
        SANDBOX_RUN,
        headers=admin,
        json={"code": "print(1)"},
    )

    assert response.status_code == 502, response.text
    body = response.json()
    assert body["code"] == "tool_error"
    assert "Docker is unavailable" in body["message"]


async def test_sandbox_run_requires_tools_execute(
    client: AsyncClient,
    admin: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_run(arguments, ctx):
        return {
            "stdout": "",
            "stderr": "",
            "exit_code": 0,
            "duration_ms": 0,
            "timed_out": False,
            "truncated": False,
        }

    monkeypatch.setattr(sandbox, "run_code_tool", fake_run)
    viewer = await _viewer_headers(client, admin)

    response = await client.post(
        SANDBOX_RUN,
        headers=viewer,
        json={"code": "print(1)"},
    )

    assert response.status_code == 403, response.text
    assert response.json()["code"] == "permission_denied"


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
