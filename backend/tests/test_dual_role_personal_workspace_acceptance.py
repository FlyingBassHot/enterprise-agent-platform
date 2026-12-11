"""End-to-end acceptance for dual roles and the personal workspace.

A freshly created ordinary account must be able to use a published Agent in
its own workspace, create/read/update files through the Agent tools, and see
those files in the ordinary user file API -- with no administrator
configuration beyond creating the account.
"""

from __future__ import annotations

from pathlib import Path

from httpx import AsyncClient, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.contracts import ToolContext, UserContext
from app.core.policy import PolicyEffect, decide_tool_call
from app.modules.execution.models import AgentExecution
from app.modules.tool.builtin import build_descriptors, tool_handlers
from app.modules.workspace.models import FILE_ROOT_KIND_PERSONAL, FileRoot
from app.modules.workspace.service import WorkspaceService
from tests.test_agents import create_user, unique_name
from tests.test_personal_workspace import _published_agent
from tests.test_workspace import create_root, upload

API = "/api/v1"
WORKSPACES = f"{API}/workspaces"


async def _post_user(
    client: AsyncClient, admin: dict[str, str], extra: dict
) -> Response:
    payload = {
        "username": unique_name("acceptance-role"),
        "password": "acceptance-pass-123",
        "display_name": "role probe",
    }
    payload.update(extra)
    return await client.post(f"{API}/users", headers=admin, json=payload)


async def _personal_root(db: AsyncSession, user_id: str) -> FileRoot:
    db.expire_all()
    root = await db.scalar(
        select(FileRoot).where(
            FileRoot.owner_id == user_id,
            FileRoot.kind == FILE_ROOT_KIND_PERSONAL,
        )
    )
    assert root is not None, f"no personal root provisioned for {user_id}"
    return root


def _context(
    user_id: str, username: str, workspace_path: Path, tool_name: str
) -> ToolContext:
    return ToolContext(
        user=UserContext(user_id=user_id, username=username),
        tool_name=tool_name,
        workspace_path=str(workspace_path),
        workspace_writable=True,
        workspace_personal=True,
        workspace_owner_id=user_id,
    )


async def test_admin_creates_only_admin_and_user_roles(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    created_admin = await _post_user(client, admin, {"role": "admin"})
    assert created_admin.status_code == 201, created_admin.text
    assert created_admin.json()["role"] == "admin"
    assert created_admin.json()["roles"] == ["admin"]
    assert created_admin.json()["is_superuser"] is True

    created_user = await _post_user(client, admin, {"role": "user"})
    assert created_user.status_code == 201, created_user.text
    assert created_user.json()["role"] == "user"
    assert created_user.json()["roles"] == ["user"]
    assert created_user.json()["is_superuser"] is False

    developer = await _post_user(client, admin, {"role": "developer"})
    assert developer.status_code == 422, developer.text
    assert developer.json()["code"] == "validation_error"

    viewer = await _post_user(client, admin, {"role_names": ["viewer"]})
    assert viewer.status_code == 422, viewer.text
    assert viewer.json()["code"] == "validation_error"


async def test_ordinary_user_cannot_promote_itself(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    _username, headers, user_id = await create_user(client, admin, role="user")

    promote = await client.patch(
        f"{API}/users/{user_id}", headers=headers, json={"role": "admin"}
    )
    assert promote.status_code == 403, promote.text
    assert promote.json()["code"] == "permission_denied"

    alias = await client.patch(
        f"{API}/users/{user_id}", headers=headers, json={"role_names": ["admin"]}
    )
    assert alias.status_code == 403, alias.text

    me = await client.get(f"{API}/auth/me", headers=headers)
    assert me.status_code == 200, me.text
    assert me.json()["role"] == "user"
    assert me.json()["roles"] == ["user"]


async def test_last_active_admin_cannot_be_demoted_or_disabled(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    me = await client.get(f"{API}/auth/me", headers=admin)
    assert me.status_code == 200, me.text
    admin_id = me.json()["id"]

    demote = await client.patch(
        f"{API}/users/{admin_id}", headers=admin, json={"role": "user"}
    )
    assert demote.status_code == 422, demote.text
    assert demote.json()["code"] == "validation_error"

    disable = await client.patch(
        f"{API}/users/{admin_id}", headers=admin, json={"is_active": False}
    )
    assert disable.status_code == 422, disable.text
    assert disable.json()["code"] == "validation_error"

    # The guard protects only the *last* active administrator.
    second = await _post_user(client, admin, {"role": "admin"})
    assert second.status_code == 201, second.text
    demoted = await client.patch(
        f"{API}/users/{second.json()['id']}", headers=admin, json={"role": "user"}
    )
    assert demoted.status_code == 200, demoted.text
    assert demoted.json()["role"] == "user"


async def test_new_user_gets_personal_root_and_conversation(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    agent = await _published_agent(client, admin)
    username, headers, user_id = await create_user(client, admin, role="user")

    root = await _personal_root(db, user_id)
    assert root.storage_path == f"users/{user_id}/data"
    assert root.name == f"个人工作区-{username}"
    assert (Path(get_settings().storage_dir) / root.storage_path).is_dir()

    roots = await client.get(
        f"{WORKSPACES}/agents/{agent['id']}/file-roots", headers=headers
    )
    assert roots.status_code == 200, roots.text
    personal = [row for row in roots.json() if row["kind"] == "personal"]
    assert [row["id"] for row in personal] == [root.id]
    assert personal[0]["permission"] == "write"

    created = await client.post(
        f"{WORKSPACES}/agents/{agent['id']}/conversations",
        headers=headers,
        json={"title": "acceptance"},
    )
    assert created.status_code == 201, created.text
    assert created.json()["root_id"] == root.id

    execution = AgentExecution(
        agent_id=agent["id"],
        agent_version_id=agent["current_version_id"],
        agent_version=1,
        user_id=user_id,
        conversation_id=created.json()["id"],
        mode="agent",
        status="failed",
        input_text="acceptance",
    )
    db.add(execution)
    await db.commit()

    facts = await WorkspaceService(db).resolve_execution_workspace(
        UserContext(user_id=user_id, username=username), execution.id
    )
    assert facts.bound is True
    assert facts.personal is True
    assert facts.writable is True
    assert facts.owner_id == user_id
    assert facts.workspace_id == root.id
    assert facts.path == str(
        (Path(get_settings().storage_dir) / "users" / user_id / "data").resolve()
    )


async def test_personal_root_supports_agent_tools_and_user_file_api(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    username, headers, user_id = await create_user(client, admin, role="user")
    root = await _personal_root(db, user_id)
    workspace = WorkspaceService(db).root_path(root)
    handlers = tool_handlers()

    before = await client.get(f"{API}/user/storage/quota", headers=headers)
    assert before.status_code == 200, before.text
    assert before.json()["file_bytes"] == 0

    written = await handlers["platform_write_file"](
        {"path": "notes/brief.md", "content": "draft"},
        _context(user_id, username, workspace, "platform_write_file"),
    )
    assert written["created"] is True
    assert written["size"] == len(b"draft")

    listing = await client.get(
        f"{API}/user/files", headers=headers, params={"path": "notes"}
    )
    assert listing.status_code == 200, listing.text
    assert [entry["name"] for entry in listing.json()["entries"]] == ["brief.md"]

    downloaded = await client.get(
        f"{API}/user/files/download",
        headers=headers,
        params={"path": "notes/brief.md"},
    )
    assert downloaded.status_code == 200, downloaded.text
    assert downloaded.content == b"draft"

    after_write = await client.get(f"{API}/user/storage/quota", headers=headers)
    assert after_write.json()["file_bytes"] == len(b"draft")
    assert after_write.json()["used_bytes"] == len(b"draft")

    replaced = await handlers["platform_replace_in_file"](
        {"path": "notes/brief.md", "old": "draft", "new": "final version"},
        _context(user_id, username, workspace, "platform_replace_in_file"),
    )
    assert replaced["replacements"] == 1
    assert replaced["size"] == len(b"final version")

    modified = await client.get(
        f"{API}/user/files/download",
        headers=headers,
        params={"path": "notes/brief.md"},
    )
    assert modified.status_code == 200, modified.text
    assert modified.content == b"final version"
    after_replace = await client.get(f"{API}/user/storage/quota", headers=headers)
    assert after_replace.json()["file_bytes"] == len(b"final version")

    read_back = await handlers["platform_read_file"](
        {"path": "notes/brief.md"},
        _context(user_id, username, workspace, "platform_read_file"),
    )
    assert read_back["content"] == "final version"

    # Personal-workspace writes are low risk; deletion stays approval-gated.
    descriptors = {descriptor.name: descriptor for descriptor in build_descriptors()}
    for name in ("platform_write_file", "platform_replace_in_file"):
        decision = decide_tool_call(
            descriptors[name],
            bound=True,
            access_allowed=True,
            personal_workspace=True,
        )
        assert decision.effect is PolicyEffect.ALLOW, (name, decision)
    shared_write = decide_tool_call(
        descriptors["platform_write_file"], bound=True, personal_workspace=False
    )
    assert shared_write.effect is PolicyEffect.REQUIRE_APPROVAL
    delete = decide_tool_call(
        descriptors["platform_delete_file"],
        bound=True,
        access_allowed=True,
        personal_workspace=True,
    )
    assert delete.effect is PolicyEffect.REQUIRE_APPROVAL


async def test_personal_workspace_boundaries(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    agent = await _published_agent(client, admin)
    username_a, _headers_a, user_a = await create_user(client, admin, role="user")
    _username_b, headers_b, user_b = await create_user(client, admin, role="user")
    assert user_a != user_b

    root_a = await _personal_root(db, user_a)
    workspace_a = WorkspaceService(db).root_path(root_a)
    await tool_handlers()["platform_write_file"](
        {"path": "private.txt", "content": "secret"},
        _context(user_a, username_a, workspace_a, "platform_write_file"),
    )

    roots_b = await client.get(
        f"{WORKSPACES}/agents/{agent['id']}/file-roots", headers=headers_b
    )
    assert roots_b.status_code == 200, roots_b.text
    assert root_a.id not in {row["id"] for row in roots_b.json()}

    base = f"{WORKSPACES}/agents/{agent['id']}/file-roots/{root_a.id}"
    entries = await client.get(f"{base}/entries", headers=headers_b)
    assert entries.status_code == 404, entries.text
    content = await client.get(
        f"{base}/content", headers=headers_b, params={"path": "private.txt"}
    )
    assert content.status_code == 404, content.text
    hijack = await upload(client, headers_b, agent["id"], root_a.id, "hijack.txt")
    assert hijack.status_code == 404, hijack.text

    # The ordinary user file API is owner-scoped too.
    foreign_listing = await client.get(
        f"{API}/user/files", headers=headers_b, params={"owner_id": user_a}
    )
    assert foreign_listing.status_code == 403, foreign_listing.text
    stolen = await client.get(
        f"{API}/user/files/download",
        headers=headers_b,
        params={"path": "private.txt", "owner_id": user_a},
    )
    assert stolen.status_code == 403, stolen.text

    # Ordinary users cannot create shared roots or grant Agents access.
    denied_root = await client.post(
        f"{API}/file-roots",
        headers=headers_b,
        json={"name": unique_name("shared-root"), "description": "denied"},
    )
    assert denied_root.status_code == 403, denied_root.text
    shared = await create_root(client, admin)
    denied_grant = await client.post(
        f"{API}/file-roots/{shared['id']}/permissions",
        headers=headers_b,
        json={"agent_id": agent["id"], "permission": "write"},
    )
    assert denied_grant.status_code == 403, denied_grant.text
