from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.contracts import UserContext
from app.core.exceptions import ConflictError
from app.modules.execution.models import AgentExecution, Conversation
from app.modules.workspace.models import FILE_ROOT_KIND_PERSONAL, FileRoot
from app.modules.workspace.service import WorkspaceService
from tests.test_agents import (
    agent_config,
    create_model_config,
    create_prompt,
    create_user,
)
from tests.test_workspace import create_root, grant_agent, upload

API = "/api/v1"
WORKSPACES = f"{API}/workspaces"


def _unique(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


async def _published_agent(client: AsyncClient, admin: dict[str, str]) -> dict:
    """Publish an agent usable by both supported roles."""

    config_id = await create_model_config(client, admin)
    bundle = await create_prompt(client, admin)
    config = agent_config(config_id=config_id, prompt_id=bundle["prompt"]["id"])
    config["permissions"]["required_permissions"] = []
    config["permissions"]["allowed_roles"] = ["admin", "user"]
    created = await client.post(
        f"{API}/agents",
        headers=admin,
        json={
            "name": _unique("agent"),
            "description": "personal workspace test",
            "config": config,
        },
    )
    assert created.status_code == 201, created.text
    published = await client.post(
        f"{API}/agents/{created.json()['id']}/publish", headers=admin
    )
    assert published.status_code == 200, published.text
    return published.json()


async def _me(client: AsyncClient, headers: dict[str, str]) -> dict:
    response = await client.get(f"{API}/auth/me", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


async def _personal_roots(
    client: AsyncClient, headers: dict[str, str], agent_id: str
) -> list[dict]:
    response = await client.get(
        f"{WORKSPACES}/agents/{agent_id}/file-roots", headers=headers
    )
    assert response.status_code == 200, response.text
    return [row for row in response.json() if row["kind"] == "personal"]


async def test_ensure_personal_root_is_idempotent_and_fixed(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    me = await _me(client, admin)
    service = WorkspaceService(db)

    root = await service.ensure_personal_root(me["id"], me["username"])
    assert root.kind == FILE_ROOT_KIND_PERSONAL
    assert root.owner_id == me["id"]
    assert root.storage_path == f"users/{me['id']}/data"
    assert root.name == f"个人工作区-{me['username']}"
    assert (Path(get_settings().storage_dir) / root.storage_path).is_dir()

    again = await service.ensure_personal_root(me["id"], me["username"])
    assert again.id == root.id
    count = await db.scalar(
        select(func.count())
        .select_from(FileRoot)
        .where(
            FileRoot.owner_id == me["id"],
            FileRoot.kind == FILE_ROOT_KIND_PERSONAL,
        )
    )
    assert count == 1

    actor = UserContext(user_id=me["id"], username=me["username"])
    own = await service.personal_root(actor)
    assert own is not None
    assert own.id == root.id
    stranger = UserContext(user_id="missing-user", username="missing")
    assert await service.personal_root(stranger) is None

    # register/login seeds the same root rather than a second one.
    conversation = await client.post(
        f"{WORKSPACES}/agents/{(await _published_agent(client, admin))['id']}/"
        "conversations",
        headers=admin,
        json={"title": "personal"},
    )
    assert conversation.status_code == 201, conversation.text
    assert conversation.json()["root_id"] == root.id


async def test_ensure_personal_root_rejects_foreign_storage_path(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    owner_id = f"ghost-{uuid.uuid4().hex[:8]}"
    path = f"users/{owner_id}/data"
    db.add(
        FileRoot(
            id=_unique("root"),
            name=_unique("foreign-path"),
            description="foreign",
            owner_id="someone-else",
            storage_path=path,
            kind="shared",
        )
    )
    await db.commit()

    with pytest.raises(ConflictError):
        await WorkspaceService(db).ensure_personal_root(owner_id, "ghost")


async def test_personal_workspace_needs_no_agent_grant(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    agent = await _published_agent(client, admin)
    username, headers, user_id = await create_user(client, admin, role="user")

    roots = await _personal_roots(client, headers, agent["id"])
    assert [row["id"] for row in roots] == [
        (await WorkspaceService(db).ensure_personal_root(user_id, username)).id
    ]
    root_id = roots[0]["id"]
    assert roots[0]["permission"] == "write"

    created = await client.post(
        f"{WORKSPACES}/agents/{agent['id']}/conversations",
        headers=headers,
        json={"title": "personal access"},
    )
    assert created.status_code == 201, created.text
    assert created.json()["root_id"] == root_id

    uploaded = await upload(
        client, headers, agent["id"], root_id, "notes/personal.txt", b"private"
    )
    assert uploaded.status_code == 201, uploaded.text
    read = await client.get(
        f"{WORKSPACES}/agents/{agent['id']}/file-roots/{root_id}/content",
        headers=headers,
        params={"path": "notes/personal.txt"},
    )
    assert read.status_code == 200, read.text
    assert read.content == b"private"
    entries = await client.get(
        f"{WORKSPACES}/agents/{agent['id']}/file-roots/{root_id}/entries",
        headers=headers,
        params={"path": "notes"},
    )
    assert entries.status_code == 200, entries.text
    assert [row["name"] for row in entries.json()] == ["personal.txt"]
    deleted = await client.delete(
        f"{WORKSPACES}/agents/{agent['id']}/file-roots/{root_id}/files",
        headers=headers,
        params={"path": "notes/personal.txt"},
    )
    assert deleted.status_code == 204, deleted.text

    assert (
        await db.scalar(
            select(func.count())
            .select_from(FileRoot)
            .where(FileRoot.id == root_id, FileRoot.kind == FILE_ROOT_KIND_PERSONAL)
        )
        == 1
    )


async def test_personal_workspace_resolves_without_acl(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    agent = await _published_agent(client, admin)
    username, headers, user_id = await create_user(client, admin, role="user")
    created = await client.post(
        f"{WORKSPACES}/agents/{agent['id']}/conversations",
        headers=headers,
        json={"title": "facts"},
    )
    assert created.status_code == 201, created.text
    root_id = created.json()["root_id"]

    execution = AgentExecution(
        agent_id=agent["id"],
        agent_version_id=agent["current_version_id"],
        agent_version=1,
        user_id=user_id,
        conversation_id=created.json()["id"],
        mode="agent",
        status="failed",
        input_text="facts",
    )
    db.add(execution)
    await db.commit()

    actor = UserContext(user_id=user_id, username=username)
    facts = await WorkspaceService(db).resolve_execution_workspace(actor, execution.id)
    assert facts.bound is True
    assert facts.workspace_id == root_id
    assert facts.writable is True
    assert facts.personal is True
    assert facts.owner_id == user_id
    assert facts.path == str(
        (Path(get_settings().storage_dir) / "users" / user_id / "data").resolve()
    )

    other = UserContext(user_id=_unique("stranger"), username="stranger")
    stranger = await WorkspaceService(db).resolve_execution_workspace(other, execution.id)
    assert stranger.bound is False


async def test_personal_workspace_is_owner_scoped(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    agent = await _published_agent(client, admin)
    username_a, headers_a, _user_a = await create_user(client, admin, role="user")
    _, headers_b, _user_b = await create_user(client, admin, role="user")
    assert username_a

    roots_a = await _personal_roots(client, headers_a, agent["id"])
    roots_b = await _personal_roots(client, headers_b, agent["id"])
    assert roots_a and roots_b
    assert {row["id"] for row in roots_a}.isdisjoint({row["id"] for row in roots_b})

    blocked = await client.get(
        f"{WORKSPACES}/agents/{agent['id']}/file-roots/{roots_a[0]['id']}/entries",
        headers=headers_b,
    )
    assert blocked.status_code == 404, blocked.text
    blocked_upload = await upload(
        client, headers_b, agent["id"], roots_a[0]["id"], "hijack.txt"
    )
    assert blocked_upload.status_code == 404, blocked_upload.text

    # Even an administrator cannot enter another user's personal workspace.
    admin_blocked = await client.get(
        f"{WORKSPACES}/agents/{agent['id']}/file-roots/{roots_a[0]['id']}/entries",
        headers=admin,
    )
    assert admin_blocked.status_code == 404, admin_blocked.text


async def test_shared_root_still_requires_grant_and_acl(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    agent = await _published_agent(client, admin)
    shared = await create_root(client, admin)
    _username, headers, user_id = await create_user(client, admin, role="user")

    ungranted = await client.get(
        f"{WORKSPACES}/agents/{agent['id']}/file-roots/{shared['id']}/entries",
        headers=admin,
    )
    assert ungranted.status_code == 404, ungranted.text

    await grant_agent(client, admin, shared["id"], agent["id"], "write")
    owner_view = await client.get(
        f"{WORKSPACES}/agents/{agent['id']}/file-roots/{shared['id']}/entries",
        headers=admin,
    )
    assert owner_view.status_code == 200, owner_view.text

    no_acl = await client.get(
        f"{WORKSPACES}/agents/{agent['id']}/file-roots/{shared['id']}/entries",
        headers=headers,
    )
    assert no_acl.status_code == 404, no_acl.text

    grant = await client.post(
        f"{API}/permissions/grant",
        headers=admin,
        json={
            "resource_type": "file_root",
            "resource_id": shared["id"],
            "subject_type": "user",
            "subject_id": user_id,
            "actions": ["read"],
        },
    )
    assert grant.status_code == 201, grant.text
    granted = await client.get(
        f"{WORKSPACES}/agents/{agent['id']}/file-roots/{shared['id']}/entries",
        headers=headers,
    )
    assert granted.status_code == 200, granted.text


async def test_branch_without_root_inherits_personal_workspace(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    agent = await _published_agent(client, admin)
    me = await _me(client, admin)
    legacy = Conversation(
        agent_id=agent["id"],
        user_id=me["id"],
        root_id=None,
        title="legacy",
    )
    db.add(legacy)
    await db.commit()

    branched = await client.post(
        f"{WORKSPACES}/agents/{agent['id']}/conversations/{legacy.id}/branches",
        headers=admin,
        json={"title": "legacy branch"},
    )
    assert branched.status_code == 201, branched.text
    personal = await WorkspaceService(db).ensure_personal_root(
        me["id"], me["username"]
    )
    assert branched.json()["root_id"] == personal.id


async def test_registration_provisions_one_personal_root(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    username, headers, user_id = await create_user(client, admin, role="user")
    roots = await _personal_roots(
        client, headers, (await _published_agent(client, admin))["id"]
    )
    assert len(roots) == 1
    assert roots[0]["name"] == f"个人工作区-{username}"
    assert roots[0]["id"] == (
        await WorkspaceService(db).ensure_personal_root(user_id, username)
    ).id


async def test_management_endpoints_still_require_admin(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    _, headers, _user_id = await create_user(client, admin, role="user")
    denied = await client.post(
        f"{API}/file-roots",
        headers=headers,
        json={"name": _unique("user-root"), "description": "denied"},
    )
    assert denied.status_code == 403, denied.text
