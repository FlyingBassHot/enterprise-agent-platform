from __future__ import annotations

import uuid
from typing import Any

import pytest
from httpx import AsyncClient

from app.core.contracts import ToolContext, ToolDescriptor, ToolInvocation, UserContext
from app.infrastructure.database.session import init_db
from app.modules.tool.registry import native_registry
from app.modules.tool.service import ToolService

API = "/api/v1"
ECHO_TOOL = "test_denial_echo"
OTHER_TOOL = "test_denial_other"


async def _echo_handler(arguments: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    return {"echo": arguments["text"]}


async def _other_handler(arguments: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    return {"other": True}


@pytest.fixture(autouse=True)
def isolate_native_registry():
    native_registry.clear()
    yield
    native_registry.clear()


@pytest.fixture
async def clean_db(db):
    await init_db()
    return db


@pytest.fixture
async def service(clean_db) -> ToolService:
    native_registry.register(
        ToolDescriptor(
            name=ECHO_TOOL,
            description="Echo text",
            input_schema={
                "type": "object",
                "properties": {"text": {"type": "string"}},
                "required": ["text"],
            },
            risk_level="low",
            timeout_seconds=5,
        ),
        _echo_handler,
    )
    native_registry.register(
        ToolDescriptor(
            name=OTHER_TOOL,
            description="Another tool",
            input_schema={"type": "object", "properties": {}},
            risk_level="low",
            timeout_seconds=5,
        ),
        _other_handler,
    )
    tool_service = ToolService(clean_db)
    await tool_service.sync_native()
    return tool_service


async def _create_ordinary_user(
    client: AsyncClient, admin: dict[str, str]
) -> tuple[str, dict[str, str]]:
    username = f"denied-{uuid.uuid4().hex[:10]}"
    password = "denied-pass-123"
    created = await client.post(
        f"{API}/users",
        headers=admin,
        json={"username": username, "password": password, "role_names": ["user"]},
    )
    assert created.status_code == 201, created.text
    login = await client.post(
        f"{API}/auth/login", json={"username": username, "password": password}
    )
    assert login.status_code == 200, login.text
    return created.json()["id"], {
        "Authorization": f"Bearer {login.json()['access_token']}"
    }


async def _tool_id(client: AsyncClient, admin: dict[str, str], name: str) -> str:
    response = await client.get(f"{API}/tools", headers=admin)
    assert response.status_code == 200, response.text
    for item in response.json():
        if item["name"] == name:
            return item["id"]
    raise AssertionError(f"{name} is not registered")


async def _put_denials(
    client: AsyncClient,
    admin: dict[str, str],
    tool_id: str,
    user_ids: list[str],
) -> None:
    response = await client.put(
        f"{API}/tools/{tool_id}/denials",
        headers=admin,
        json={"user_ids": user_ids},
    )
    assert response.status_code == 200, response.text


async def test_denied_tool_is_denied_and_other_tools_still_run(
    service: ToolService,
    client: AsyncClient,
    admin: dict[str, str],
) -> None:
    user_id, _ = await _create_ordinary_user(client, admin)
    echo_id = await _tool_id(client, admin, ECHO_TOOL)

    await _put_denials(client, admin, echo_id, [user_id])

    tools = await client.get(f"{API}/tools", headers=admin)
    assert tools.status_code == 200, tools.text
    echo = next(item for item in tools.json() if item["id"] == echo_id)
    assert user_id in echo["denied_user_ids"]

    actor = UserContext(user_id=user_id, username="denied-user", permissions=set())
    denied = await service.execute(
        ToolInvocation(
            tool_name=ECHO_TOOL, arguments={"text": "hi"}, user_id=user_id
        ),
        actor,
    )
    assert denied.status == "denied"
    assert denied.ok is False
    assert denied.error == "管理员已禁止该用户使用此工具"

    # Denying one tool must not deny another tool for the same user.
    other = await service.execute(
        ToolInvocation(tool_name=OTHER_TOOL, arguments={}, user_id=user_id),
        actor,
    )
    assert other.status == "success"
    assert other.output == {"other": True}


async def test_non_admin_cannot_manage_tool_denials(
    service: ToolService,
    client: AsyncClient,
    admin: dict[str, str],
) -> None:
    user_id, user = await _create_ordinary_user(client, admin)
    echo_id = await _tool_id(client, admin, ECHO_TOOL)

    read = await client.get(f"{API}/tools/{echo_id}/denials", headers=user)
    assert read.status_code == 403, read.text
    assert read.json()["code"] == "permission_denied"

    write = await client.put(
        f"{API}/tools/{echo_id}/denials",
        headers=user,
        json={"user_ids": [user_id]},
    )
    assert write.status_code == 403, write.text
    assert write.json()["code"] == "permission_denied"


async def test_denials_reject_unknown_user(
    service: ToolService,
    client: AsyncClient,
    admin: dict[str, str],
) -> None:
    echo_id = await _tool_id(client, admin, ECHO_TOOL)
    response = await client.put(
        f"{API}/tools/{echo_id}/denials",
        headers=admin,
        json={"user_ids": [str(uuid.uuid4())]},
    )
    assert 400 <= response.status_code < 500, response.text
