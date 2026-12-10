from __future__ import annotations

import asyncio
import uuid
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.modules.execution.models import AgentExecution, AgentTask
from tests.test_agents import (  # noqa: F401  (imports register models)
    create_agent,
    create_model_config,
    create_prompt,
    create_user,
)

API = "/api/v1"
WORKSPACES = f"{API}/workspaces"
TERMINAL = {"completed", "failed", "incomplete", "cancelled"}


async def wait_for_execution(
    client: AsyncClient, headers: dict[str, str], execution_id: str, timeout: float = 15.0
) -> dict:
    """Let scheduled runs finish so they do not hold SQLite locks into later tests."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    status = "unknown"
    while loop.time() < deadline:
        response = await client.get(f"{API}/executions/{execution_id}", headers=headers)
        assert response.status_code == 200, response.text
        detail = response.json()
        status = detail["status"]
        if status in TERMINAL:
            return detail
        await asyncio.sleep(0.05)
    raise AssertionError(
        f"execution {execution_id} did not finish in {timeout}s (status={status})"
    )


def unique_name(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


async def published_agent(
    client: AsyncClient, admin: dict[str, str], **config_overrides
) -> dict:
    config_id = await create_model_config(client, admin)
    prompt_bundle = await create_prompt(client, admin)
    agent = await create_agent(
        client,
        admin,
        config_id=config_id,
        prompt_id=prompt_bundle["prompt"]["id"],
        **config_overrides,
    )
    response = await client.post(f"{API}/agents/{agent['id']}/publish", headers=admin)
    assert response.status_code == 200, response.text
    return response.json()


async def create_root(client: AsyncClient, admin: dict[str, str]) -> dict:
    response = await client.post(
        f"{API}/file-roots",
        headers=admin,
        json={"name": unique_name("root"), "description": "workspace root"},
    )
    assert response.status_code == 201, response.text
    return response.json()


async def grant_agent(
    client: AsyncClient, admin: dict[str, str], root_id: str, agent_id: str, permission: str
) -> None:
    response = await client.post(
        f"{API}/file-roots/{root_id}/permissions",
        headers=admin,
        json={"agent_id": agent_id, "permission": permission},
    )
    assert response.status_code == 201, response.text


async def upload(
    client: AsyncClient,
    headers: dict[str, str],
    agent_id: str,
    root_id: str,
    path: str,
    data: bytes = b"hello",
):
    return await client.post(
        f"{WORKSPACES}/agents/{agent_id}/file-roots/{root_id}/files",
        headers=headers,
        data={"path": path},
        files={"file": ("upload.txt", data, "text/plain")},
    )


async def test_usable_agents_honor_snapshot_permissions(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    # Plain users cannot manage agents, so the published agent must not
    # require administrator permissions to run.
    published = await published_agent(client, admin, required_permissions=[])

    draft_config = await create_model_config(client, admin)
    draft_prompt = await create_prompt(client, admin)
    draft = await create_agent(
        client,
        admin,
        config_id=draft_config,
        prompt_id=draft_prompt["prompt"]["id"],
    )

    listed = await client.get(f"{WORKSPACES}/agents", headers=admin)
    assert listed.status_code == 200, listed.text
    ids = {agent["id"] for agent in listed.json()}
    assert published["id"] in ids
    assert draft["id"] not in ids
    entry = next(agent for agent in listed.json() if agent["id"] == published["id"])
    assert entry["current_version"] == 1
    assert entry["status"] == "published"
    assert entry["published_at"] is not None

    _, member_headers, _ = await create_user(client, admin)
    member_list = await client.get(f"{WORKSPACES}/agents", headers=member_headers)
    assert member_list.status_code == 200, member_list.text
    assert published["id"] in {agent["id"] for agent in member_list.json()}
    assert draft["id"] not in {agent["id"] for agent in member_list.json()}


async def test_conversations_are_scoped_to_path_agent(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    agent_a = await published_agent(client, admin)
    agent_b = await published_agent(client, admin)

    created = await client.post(
        f"{WORKSPACES}/agents/{agent_a['id']}/conversations",
        headers=admin,
        json={"title": "A only"},
    )
    assert created.status_code == 201, created.text
    conversation = created.json()
    assert conversation["agent_id"] == agent_a["id"]

    listed_a = await client.get(
        f"{WORKSPACES}/agents/{agent_a['id']}/conversations", headers=admin
    )
    assert listed_a.status_code == 200
    assert conversation["id"] in {row["id"] for row in listed_a.json()}

    listed_b = await client.get(
        f"{WORKSPACES}/agents/{agent_b['id']}/conversations", headers=admin
    )
    assert listed_b.status_code == 200
    assert conversation["id"] not in {row["id"] for row in listed_b.json()}

    cross = await client.get(
        f"{WORKSPACES}/agents/{agent_b['id']}/conversations/{conversation['id']}",
        headers=admin,
    )
    assert cross.status_code == 404, cross.text
    cross_messages = await client.get(
        f"{WORKSPACES}/agents/{agent_b['id']}/conversations/{conversation['id']}/messages",
        headers=admin,
    )
    assert cross_messages.status_code == 404, cross_messages.text

    same = await client.get(
        f"{WORKSPACES}/agents/{agent_a['id']}/conversations/{conversation['id']}",
        headers=admin,
    )
    assert same.status_code == 200, same.text
    messages = await client.get(
        f"{WORKSPACES}/agents/{agent_a['id']}/conversations/{conversation['id']}/messages",
        headers=admin,
    )
    assert messages.status_code == 200, messages.text


async def test_conversation_workspace_path_is_stored_and_validated(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    agent = await published_agent(client, admin)
    base = f"{WORKSPACES}/agents/{agent['id']}/conversations"

    created = await client.post(
        base, headers=admin, json={"title": "foldered", "workspace_path": "项目A"}
    )
    assert created.status_code == 201, created.text
    conversation = created.json()
    assert conversation["workspace_path"] == "项目A"

    listed = await client.get(base, headers=admin)
    assert listed.status_code == 200, listed.text
    entry = next(row for row in listed.json() if row["id"] == conversation["id"])
    assert entry["workspace_path"] == "项目A"

    defaulted = await client.post(base, headers=admin, json={"title": "default"})
    assert defaulted.status_code == 201, defaulted.text
    assert defaulted.json()["workspace_path"] == ""

    implicit = await client.post(base, headers=admin)
    assert implicit.status_code == 201, implicit.text
    assert implicit.json()["workspace_path"] == ""

    before = {row["id"] for row in (await client.get(base, headers=admin)).json()}
    for title, bad_path in (
        ("traversal", "../x"),
        ("absolute", "/abs"),
        ("backslash", "a\\b"),
    ):
        rejected = await client.post(
            base, headers=admin, json={"title": title, "workspace_path": bad_path}
        )
        assert rejected.status_code == 422, rejected.text
    after = (await client.get(base, headers=admin)).json()
    assert {row["id"] for row in after} == before
    assert not {row["title"] for row in after} & {"traversal", "absolute", "backslash"}


async def test_executions_and_tasks_are_agent_scoped(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    agent_a = await published_agent(client, admin)
    agent_b = await published_agent(client, admin)
    me = await client.get(f"{API}/auth/me", headers=admin)
    user_id = me.json()["id"]

    task_a = AgentTask(agent_id=agent_a["id"], user_id=user_id, goal="task A")
    task_b = AgentTask(agent_id=agent_b["id"], user_id=user_id, goal="task B")
    db.add_all([task_a, task_b])
    await db.flush()
    execution_a = AgentExecution(
        agent_id=agent_a["id"],
        agent_version_id=agent_a["current_version_id"],
        agent_version=1,
        user_id=user_id,
        mode="agent",
        status="completed",
        input_text="A",
    )
    execution_b = AgentExecution(
        agent_id=agent_b["id"],
        agent_version_id=agent_b["current_version_id"],
        agent_version=1,
        user_id=user_id,
        mode="agent",
        status="completed",
        input_text="B",
    )
    db.add_all([execution_a, execution_b])
    await db.commit()

    executions_a = await client.get(
        f"{WORKSPACES}/agents/{agent_a['id']}/executions", headers=admin
    )
    assert executions_a.status_code == 200, executions_a.text
    execution_ids = {row["id"] for row in executions_a.json()}
    assert execution_a.id in execution_ids
    assert execution_b.id not in execution_ids
    assert {row["agent_id"] for row in executions_a.json()} == {agent_a["id"]}

    tasks_a = await client.get(
        f"{WORKSPACES}/agents/{agent_a['id']}/tasks", headers=admin
    )
    assert tasks_a.status_code == 200, tasks_a.text
    task_ids = {row["id"] for row in tasks_a.json()}
    assert task_a.id in task_ids
    assert task_b.id not in task_ids
    assert {row["agent_id"] for row in tasks_a.json()} == {agent_a["id"]}


async def test_file_root_upload_read_and_path_safety(
    client: AsyncClient, admin: dict[str, str], tmp_path: Path
) -> None:
    agent = await published_agent(client, admin)
    root = await create_root(client, admin)
    await grant_agent(client, admin, root["id"], agent["id"], "write")

    roots = await client.get(
        f"{WORKSPACES}/agents/{agent['id']}/file-roots", headers=admin
    )
    assert roots.status_code == 200, roots.text
    shared = [item for item in roots.json() if item["kind"] == "shared"]
    assert [item["id"] for item in shared] == [root["id"]]
    assert shared[0]["permission"] == "write"
    # The caller's personal workspace is always listed alongside shared roots.
    assert any(item["kind"] == "personal" for item in roots.json())

    uploaded = await upload(
        client, admin, agent["id"], root["id"], "docs/hello.txt", b"hello root"
    )
    assert uploaded.status_code == 201, uploaded.text
    assert uploaded.json()["path"] == "docs/hello.txt"

    entries = await client.get(
        f"{WORKSPACES}/agents/{agent['id']}/file-roots/{root['id']}/entries",
        headers=admin,
        params={"path": "docs"},
    )
    assert entries.status_code == 200, entries.text
    assert [(row["name"], row["type"]) for row in entries.json()] == [
        ("hello.txt", "file")
    ]

    content = await client.get(
        f"{WORKSPACES}/agents/{agent['id']}/file-roots/{root['id']}/content",
        headers=admin,
        params={"path": "docs/hello.txt"},
    )
    assert content.status_code == 200, content.text
    assert content.content == b"hello root"

    for bad in ("../escape.txt", "/etc/passwd", "docs/../../escape.txt"):
        response = await client.get(
            f"{WORKSPACES}/agents/{agent['id']}/file-roots/{root['id']}/content",
            headers=admin,
            params={"path": bad},
        )
        assert response.status_code == 422, (bad, response.text)
    bad_upload = await upload(
        client, admin, agent["id"], root["id"], "../escape.txt"
    )
    assert bad_upload.status_code == 422, bad_upload.text

    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    root_dir = Path(get_settings().storage_dir) / "file_roots" / root["id"]
    (root_dir / "outside-link").symlink_to(outside)
    escaped = await client.get(
        f"{WORKSPACES}/agents/{agent['id']}/file-roots/{root['id']}/content",
        headers=admin,
        params={"path": "outside-link"},
    )
    assert escaped.status_code == 422, escaped.text

    listed_root = await client.get(
        f"{WORKSPACES}/agents/{agent['id']}/file-roots/{root['id']}/entries",
        headers=admin,
    )
    assert listed_root.status_code == 200
    assert "outside-link" not in {row["name"] for row in listed_root.json()}


async def test_task_cannot_be_continued_across_agents(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    agent_a = await published_agent(client, admin)
    agent_b = await published_agent(client, admin)
    me = await client.get(f"{API}/auth/me", headers=admin)
    task = AgentTask(agent_id=agent_a["id"], user_id=me.json()["id"], goal="A task")
    db.add(task)
    await db.commit()

    response = await client.post(
        f"{API}/executions",
        headers=admin,
        json={"agent_id": agent_b["id"], "input": "continue", "task_id": task.id},
    )
    assert response.status_code == 409, response.text


async def test_file_access_intersects_user_and_agent_permissions(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    agent = await published_agent(client, admin, required_permissions=[])
    root = await create_root(client, admin)
    await grant_agent(client, admin, root["id"], agent["id"], "write")
    uploaded = await upload(
        client, admin, agent["id"], root["id"], "shared/note.txt", b"shared"
    )
    assert uploaded.status_code == 201, uploaded.text

    _, member_headers, member_id = await create_user(client, admin)

    # Agent grant alone is not enough for a non-owner user: only the caller's
    # personal root is visible.
    roots = await client.get(
        f"{WORKSPACES}/agents/{agent['id']}/file-roots", headers=member_headers
    )
    assert roots.status_code == 200, roots.text
    assert root["id"] not in {item["id"] for item in roots.json()}
    assert any(item["kind"] == "personal" for item in roots.json())
    denied = await client.get(
        f"{WORKSPACES}/agents/{agent['id']}/file-roots/{root['id']}/content",
        headers=member_headers,
        params={"path": "shared/note.txt"},
    )
    assert denied.status_code == 404, denied.text
    denied_upload = await upload(
        client, member_headers, agent["id"], root["id"], "shared/other.txt"
    )
    assert denied_upload.status_code == 404, denied_upload.text

    grant = await client.post(
        f"{API}/permissions/grant",
        headers=admin,
        json={
            "resource_type": "file_root",
            "resource_id": root["id"],
            "subject_type": "user",
            "subject_id": member_id,
            "actions": ["read"],
        },
    )
    assert grant.status_code == 201, grant.text

    roots = await client.get(
        f"{WORKSPACES}/agents/{agent['id']}/file-roots", headers=member_headers
    )
    assert roots.status_code == 200, roots.text
    shared = next(item for item in roots.json() if item["id"] == root["id"])
    # Effective permission is the intersection: agent write + user read.
    assert shared["permission"] == "read"
    assert shared["kind"] == "shared"
    readable = await client.get(
        f"{WORKSPACES}/agents/{agent['id']}/file-roots/{root['id']}/content",
        headers=member_headers,
        params={"path": "shared/note.txt"},
    )
    assert readable.status_code == 200, readable.text
    assert readable.content == b"shared"
    still_denied = await upload(
        client, member_headers, agent["id"], root["id"], "shared/other.txt"
    )
    assert still_denied.status_code == 404, still_denied.text

    regrant = await client.post(
        f"{API}/permissions/grant",
        headers=admin,
        json={
            "resource_type": "file_root",
            "resource_id": root["id"],
            "subject_type": "user",
            "subject_id": member_id,
            "actions": ["read", "write"],
        },
    )
    assert regrant.status_code == 201, regrant.text
    allowed = await upload(
        client, member_headers, agent["id"], root["id"], "shared/other.txt"
    )
    assert allowed.status_code == 201, allowed.text


async def test_shared_root_and_revocation(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    agent_a = await published_agent(client, admin)
    agent_b = await published_agent(client, admin)
    root = await create_root(client, admin)
    await grant_agent(client, admin, root["id"], agent_a["id"], "write")
    await grant_agent(client, admin, root["id"], agent_b["id"], "read")

    uploaded = await upload(
        client, admin, agent_a["id"], root["id"], "shared/report.txt", b"shared root"
    )
    assert uploaded.status_code == 201, uploaded.text

    grants = await client.get(
        f"{API}/file-roots/{root['id']}/permissions", headers=admin
    )
    assert grants.status_code == 200, grants.text
    by_agent = {row["agent_id"]: row for row in grants.json()}
    assert by_agent[agent_a["id"]]["permission"] == "write"
    assert by_agent[agent_b["id"]]["permission"] == "read"
    assert by_agent[agent_b["id"]]["agent_name"] == agent_b["name"]

    # T07: both agents can read the shared root.
    read_b = await client.get(
        f"{WORKSPACES}/agents/{agent_b['id']}/file-roots/{root['id']}/content",
        headers=admin,
        params={"path": "shared/report.txt"},
    )
    assert read_b.status_code == 200, read_b.text
    assert read_b.content == b"shared root"
    read_only_upload = await upload(
        client, admin, agent_b["id"], root["id"], "shared/b.txt"
    )
    assert read_only_upload.status_code == 403, read_only_upload.text

    # T08/T10: revoking B takes effect on the next request; A is unaffected.
    revoked = await client.delete(
        f"{API}/file-roots/{root['id']}/permissions/{agent_b['id']}", headers=admin
    )
    assert revoked.status_code == 204, revoked.text
    denied = await client.get(
        f"{WORKSPACES}/agents/{agent_b['id']}/file-roots/{root['id']}/content",
        headers=admin,
        params={"path": "shared/report.txt"},
    )
    assert denied.status_code == 404, denied.text
    roots_b = await client.get(
        f"{WORKSPACES}/agents/{agent_b['id']}/file-roots", headers=admin
    )
    # The shared root is gone; the personal workspace stays listed.
    assert root["id"] not in {item["id"] for item in roots_b.json()}
    assert all(item["kind"] == "personal" for item in roots_b.json())
    still_ok = await client.get(
        f"{WORKSPACES}/agents/{agent_a['id']}/file-roots/{root['id']}/content",
        headers=admin,
        params={"path": "shared/report.txt"},
    )
    assert still_ok.status_code == 200, still_ok.text

    # Revoking again is a 404, and roles without agents:write cannot list grants.
    again = await client.delete(
        f"{API}/file-roots/{root['id']}/permissions/{agent_b['id']}", headers=admin
    )
    assert again.status_code == 404, again.text
    _, member_headers, _ = await create_user(client, admin)
    hidden = await client.get(
        f"{API}/file-roots/{root['id']}/permissions", headers=member_headers
    )
    assert hidden.status_code == 403, hidden.text


async def test_file_delete_requires_write_and_stays_in_root(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    agent = await published_agent(client, admin)
    root = await create_root(client, admin)
    await grant_agent(client, admin, root["id"], agent["id"], "write")
    uploaded = await upload(client, admin, agent["id"], root["id"], "docs/a.txt", b"a")
    assert uploaded.status_code == 201, uploaded.text

    await grant_agent(client, admin, root["id"], agent["id"], "read")
    read_only = await client.delete(
        f"{WORKSPACES}/agents/{agent['id']}/file-roots/{root['id']}/files",
        headers=admin,
        params={"path": "docs/a.txt"},
    )
    assert read_only.status_code == 403, read_only.text

    await grant_agent(client, admin, root["id"], agent["id"], "write")
    bad = await client.delete(
        f"{WORKSPACES}/agents/{agent['id']}/file-roots/{root['id']}/files",
        headers=admin,
        params={"path": "../escape.txt"},
    )
    assert bad.status_code == 422, bad.text
    missing = await client.delete(
        f"{WORKSPACES}/agents/{agent['id']}/file-roots/{root['id']}/files",
        headers=admin,
        params={"path": "docs/missing.txt"},
    )
    assert missing.status_code == 404, missing.text

    deleted = await client.delete(
        f"{WORKSPACES}/agents/{agent['id']}/file-roots/{root['id']}/files",
        headers=admin,
        params={"path": "docs/a.txt"},
    )
    assert deleted.status_code == 204, deleted.text
    gone = await client.get(
        f"{WORKSPACES}/agents/{agent['id']}/file-roots/{root['id']}/content",
        headers=admin,
        params={"path": "docs/a.txt"},
    )
    assert gone.status_code == 404, gone.text


async def test_disabled_agent_is_hidden_and_rejects_new_work(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    agent = await published_agent(client, admin)
    created = await client.post(
        f"{WORKSPACES}/agents/{agent['id']}/conversations",
        headers=admin,
        json={"title": "before disable"},
    )
    assert created.status_code == 201, created.text
    conversation_id = created.json()["id"]

    disabled = await client.post(f"{API}/agents/{agent['id']}/disable", headers=admin)
    assert disabled.status_code == 200, disabled.text

    # T14: the agent disappears from the work center and new work is rejected.
    listed = await client.get(f"{WORKSPACES}/agents", headers=admin)
    assert agent["id"] not in {row["id"] for row in listed.json()}
    rejected = await client.post(
        f"{API}/executions",
        headers=admin,
        json={"agent_id": agent["id"], "input": "still there?"},
    )
    assert rejected.status_code == 409, rejected.text
    history = await client.get(
        f"{WORKSPACES}/agents/{agent['id']}/conversations/{conversation_id}",
        headers=admin,
    )
    assert history.status_code == 404, history.text


async def test_enabled_agent_cannot_be_used_by_wrong_role(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    config_id = await create_model_config(client, admin)
    prompt_bundle = await create_prompt(client, admin)
    # An administrator-only audience excludes the plain user role.
    agent = await create_agent(
        client,
        admin,
        config_id=config_id,
        prompt_id=prompt_bundle["prompt"]["id"],
        required_permissions=[],
        allowed_roles=["admin"],
    )
    published = await client.post(f"{API}/agents/{agent['id']}/publish", headers=admin)
    assert published.status_code == 200, published.text

    _, member_headers, _ = await create_user(client, admin)
    listed = await client.get(f"{WORKSPACES}/agents", headers=member_headers)
    assert listed.status_code == 200, listed.text
    assert agent["id"] not in {row["id"] for row in listed.json()}
    denied = await client.post(
        f"{API}/executions",
        headers=member_headers,
        json={"agent_id": agent["id"], "input": "blocked"},
    )
    assert denied.status_code == 403, denied.text


async def test_execution_requires_explicit_agent(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    response = await client.post(
        f"{API}/executions",
        headers=admin,
        json={"input": "no agent selected"},
    )
    assert response.status_code == 422, response.text


async def test_execution_rejects_cross_agent_conversation(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    agent_a = await published_agent(client, admin)
    agent_b = await published_agent(client, admin)
    created = await client.post(
        f"{WORKSPACES}/agents/{agent_a['id']}/conversations",
        headers=admin,
        json={"title": "A only"},
    )
    assert created.status_code == 201, created.text
    conversation_id = created.json()["id"]

    response = await client.post(
        f"{API}/executions",
        headers=admin,
        json={
            "agent_id": agent_b["id"],
            "conversation_id": conversation_id,
            "input": "try to cross",
        },
    )
    assert response.status_code == 409, response.text

    from app.modules.execution.repository import ExecutionRepository

    messages = await ExecutionRepository(db).list_messages(conversation_id)
    assert messages == []


async def test_runs_bind_the_published_agent_version(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    agent = await published_agent(client, admin)
    first = await client.post(
        f"{API}/executions",
        headers=admin,
        json={"agent_id": agent["id"], "input": "version one"},
    )
    assert first.status_code == 201, first.text
    first_execution = first.json()
    assert first_execution["agent_version"] == 1
    assert first_execution["agent_version_id"] == agent["current_version_id"]
    await wait_for_execution(client, admin, first_execution["id"])

    second_publish = await client.post(f"{API}/agents/{agent['id']}/publish", headers=admin)
    assert second_publish.status_code == 200, second_publish.text
    assert second_publish.json()["current_version"] == 2

    second = await client.post(
        f"{API}/executions",
        headers=admin,
        json={"agent_id": agent["id"], "input": "version two"},
    )
    assert second.status_code == 201, second.text
    second_execution = second.json()
    assert second_execution["agent_version"] == 2
    assert second_execution["agent_version_id"] == second_publish.json()["current_version_id"]
    await wait_for_execution(client, admin, second_execution["id"])

    detail = await client.get(
        f"{API}/executions/{first_execution['id']}", headers=admin
    )
    assert detail.status_code == 200, detail.text
    assert detail.json()["agent_version"] == 1


async def test_legacy_conversation_requires_usable_agent(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    missing = await client.post(
        f"{API}/conversations",
        headers=admin,
        json={"agent_id": "does-not-exist", "title": "legacy"},
    )
    assert missing.status_code == 404, missing.text

    agent = await published_agent(client, admin)
    disabled = await client.post(f"{API}/agents/{agent['id']}/disable", headers=admin)
    assert disabled.status_code == 200, disabled.text
    rejected = await client.post(
        f"{API}/conversations",
        headers=admin,
        json={"agent_id": agent["id"], "title": "legacy"},
    )
    assert rejected.status_code == 404, rejected.text


async def test_resume_rechecks_current_agent_access(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    agent = await published_agent(client, admin)
    me = await client.get(f"{API}/auth/me", headers=admin)
    execution = AgentExecution(
        agent_id=agent["id"],
        agent_version_id=agent["current_version_id"],
        agent_version=1,
        user_id=me.json()["id"],
        mode="agent",
        status="failed",
        input_text="resume me",
    )
    db.add(execution)
    await db.commit()

    disabled = await client.post(f"{API}/agents/{agent['id']}/disable", headers=admin)
    assert disabled.status_code == 200, disabled.text
    resumed = await client.post(
        f"{API}/executions/{execution.id}/resume", headers=admin
    )
    assert resumed.status_code == 409, resumed.text


async def test_file_root_administration_requires_agents_write(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    # Shared-root administration is an administrator capability; the plain
    # user role does not hold agents:write anymore.
    _, member_headers, _ = await create_user(client, admin)
    denied_create = await client.post(
        f"{API}/file-roots",
        headers=member_headers,
        json={"name": unique_name("member-root"), "description": "not allowed"},
    )
    assert denied_create.status_code == 403, denied_create.text
    denied_list = await client.get(f"{API}/file-roots", headers=member_headers)
    assert denied_list.status_code == 403, denied_list.text

    admin_root = await create_root(client, admin)
    agent = await published_agent(client, admin)
    denied_grant = await client.post(
        f"{API}/file-roots/{admin_root['id']}/permissions",
        headers=member_headers,
        json={"agent_id": agent["id"], "permission": "write"},
    )
    assert denied_grant.status_code == 403, denied_grant.text

    all_roots = await client.get(f"{API}/file-roots", headers=admin)
    assert admin_root["id"] in {row["id"] for row in all_roots.json()}
    # The administrator's personal root is listed alongside shared roots.
    assert any(row["kind"] == "personal" for row in all_roots.json())


async def test_admin_can_view_another_user_workspace(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    _, member_headers, member_id = await create_user(client, admin)

    created = await client.post(
        f"{API}/file-roots",
        headers=admin,
        json={
            "name": unique_name("member-root"),
            "description": "member workspace",
            "owner_id": member_id,
        },
    )
    assert created.status_code == 201, created.text
    root = created.json()
    assert root["owner_id"] == member_id

    user_roots = await client.get(
        f"{API}/file-roots", headers=admin, params={"owner_id": member_id}
    )
    assert user_roots.status_code == 200, user_roots.text
    assert root["id"] in {row["id"] for row in user_roots.json()}
    assert {row["owner_id"] for row in user_roots.json()} == {member_id}

    # Plain users cannot enumerate or browse another account's workspace.
    denied_list = await client.get(
        f"{API}/file-roots", headers=member_headers, params={"owner_id": member_id}
    )
    assert denied_list.status_code == 403, denied_list.text
    denied_entries = await client.get(
        f"{API}/file-roots/{root['id']}/entries", headers=member_headers
    )
    assert denied_entries.status_code == 403, denied_entries.text

    missing = await client.get(
        f"{API}/file-roots", headers=admin, params={"owner_id": "no-such-user"}
    )
    assert missing.status_code == 404, missing.text

    target = (
        Path(get_settings().storage_dir) / "file_roots" / root["id"] / "docs"
    )
    target.mkdir(parents=True, exist_ok=True)
    (target / "note.txt").write_text("member note", encoding="utf-8")

    entries = await client.get(
        f"{API}/file-roots/{root['id']}/entries", headers=admin
    )
    assert entries.status_code == 200, entries.text
    assert [(row["name"], row["type"]) for row in entries.json()] == [
        ("docs", "directory")
    ]

    nested = await client.get(
        f"{API}/file-roots/{root['id']}/entries",
        headers=admin,
        params={"path": "docs"},
    )
    assert nested.status_code == 200, nested.text
    assert [(row["name"], row["type"]) for row in nested.json()] == [
        ("note.txt", "file")
    ]

    content = await client.get(
        f"{API}/file-roots/{root['id']}/content",
        headers=admin,
        params={"path": "docs/note.txt"},
    )
    assert content.status_code == 200, content.text
    assert content.content == b"member note"

    escape = await client.get(
        f"{API}/file-roots/{root['id']}/content",
        headers=admin,
        params={"path": "../escape.txt"},
    )
    assert escape.status_code in {400, 404, 422}, escape.text


async def test_deleting_a_symlink_keeps_the_target(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    agent = await published_agent(client, admin)
    root = await create_root(client, admin)
    await grant_agent(client, admin, root["id"], agent["id"], "write")
    uploaded = await upload(
        client, admin, agent["id"], root["id"], "docs/keep.txt", b"keep me"
    )
    assert uploaded.status_code == 201, uploaded.text

    root_dir = Path(get_settings().storage_dir) / "file_roots" / root["id"] / "docs"
    (root_dir / "link.txt").symlink_to(root_dir / "keep.txt")

    deleted = await client.delete(
        f"{WORKSPACES}/agents/{agent['id']}/file-roots/{root['id']}/files",
        headers=admin,
        params={"path": "docs/link.txt"},
    )
    assert deleted.status_code == 204, deleted.text
    assert not (root_dir / "link.txt").exists()
    kept = await client.get(
        f"{WORKSPACES}/agents/{agent['id']}/file-roots/{root['id']}/content",
        headers=admin,
        params={"path": "docs/keep.txt"},
    )
    assert kept.status_code == 200, kept.text
    assert kept.content == b"keep me"


async def test_conversations_and_runs_bind_file_root_workspaces(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    agent = await published_agent(client, admin)
    root_a = await create_root(client, admin)
    root_b = await create_root(client, admin)
    await grant_agent(client, admin, root_a["id"], agent["id"], "write")
    await grant_agent(client, admin, root_b["id"], agent["id"], "write")

    created = await client.post(
        f"{WORKSPACES}/agents/{agent['id']}/conversations",
        headers=admin,
        json={"title": "workspace A", "root_id": root_a["id"]},
    )
    assert created.status_code == 201, created.text
    conversation = created.json()
    assert conversation["root_id"] == root_a["id"]

    execution = await client.post(
        f"{API}/executions",
        headers=admin,
        json={
            "agent_id": agent["id"],
            "root_id": root_a["id"],
            "conversation_id": conversation["id"],
            "input": "inside workspace A",
        },
    )
    assert execution.status_code == 201, execution.text
    await wait_for_execution(client, admin, execution.json()["id"])

    fetched = await client.get(
        f"{WORKSPACES}/agents/{agent['id']}/conversations/{conversation['id']}",
        headers=admin,
    )
    assert fetched.status_code == 200, fetched.text
    assert fetched.json()["root_id"] == root_a["id"]

    autogenerated = await client.post(
        f"{API}/executions",
        headers=admin,
        json={"agent_id": agent["id"], "root_id": root_b["id"], "input": "new B session"},
    )
    assert autogenerated.status_code == 201, autogenerated.text
    await wait_for_execution(client, admin, autogenerated.json()["id"])
    auto_conversation = await client.get(
        f"{WORKSPACES}/agents/{agent['id']}/conversations/{autogenerated.json()['conversation_id']}",
        headers=admin,
    )
    assert auto_conversation.status_code == 200, auto_conversation.text
    assert auto_conversation.json()["root_id"] == root_b["id"]

    cross = await client.post(
        f"{API}/executions",
        headers=admin,
        json={
            "agent_id": agent["id"],
            "root_id": root_b["id"],
            "conversation_id": conversation["id"],
            "input": "wrong workspace",
        },
    )
    assert cross.status_code == 409, cross.text

    ungranted = await create_root(client, admin)
    denied = await client.post(
        f"{WORKSPACES}/agents/{agent['id']}/conversations",
        headers=admin,
        json={"title": "denied", "root_id": ungranted["id"]},
    )
    assert denied.status_code == 404, denied.text


async def test_local_directory_picker_and_registration(
    client: AsyncClient, admin: dict[str, str], tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(get_settings(), "workspace_roots", [str(tmp_path)])
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)

    listing = await client.get(f"{API}/file-system/directories", headers=admin)
    assert listing.status_code == 200, listing.text
    body = listing.json()
    assert body["roots"] == [str(tmp_path)]
    assert [entry["name"] for entry in body["entries"]] == ["repo"]

    nested = await client.get(
        f"{API}/file-system/directories",
        headers=admin,
        params={"path": str(repo)},
    )
    assert nested.status_code == 200, nested.text
    assert [entry["name"] for entry in nested.json()["entries"]] == ["src"]

    registered = await client.post(
        f"{API}/file-roots/register",
        headers=admin,
        json={"path": str(repo), "name": "本地仓库"},
    )
    assert registered.status_code == 201, registered.text
    root = registered.json()
    assert root["name"] == "本地仓库"

    again = await client.post(
        f"{API}/file-roots/register",
        headers=admin,
        json={"path": str(repo)},
    )
    assert again.status_code == 201, again.text
    assert again.json()["id"] == root["id"]

    outside = await client.get(
        f"{API}/file-system/directories",
        headers=admin,
        params={"path": "/etc"},
    )
    assert outside.status_code == 404, outside.text


async def test_workspace_file_tools_are_root_scoped(tmp_path: Path) -> None:
    from app.core.contracts import ToolContext, UserContext
    from app.core.exceptions import ToolError
    from app.modules.tool.builtin.files import (
        delete_file_tool,
        list_files_tool,
        read_file_tool,
        replace_in_file_tool,
        write_file_tool,
    )

    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.txt").write_text("hello\nworld", encoding="utf-8")
    ctx = ToolContext(
        user=UserContext(user_id="u", username="u", is_superuser=True),
        tool_name="platform_read_file",
        workspace_path=str(tmp_path),
        workspace_writable=True,
    )

    listed = await list_files_tool({"path": "docs"}, ctx)
    assert [entry["name"] for entry in listed["entries"]] == ["a.txt"]
    assert listed["writable"] is True

    read = await read_file_tool({"path": "docs/a.txt"}, ctx)
    assert "world" in read["content"]

    written = await write_file_tool(
        {"path": "docs/b.txt", "content": "new file"}, ctx
    )
    assert written["created"] is True
    assert (tmp_path / "docs" / "b.txt").read_text(encoding="utf-8") == "new file"

    replaced = await replace_in_file_tool(
        {"path": "docs/a.txt", "old": "world", "new": "there"}, ctx
    )
    assert replaced["replacements"] == 1
    assert "there" in (tmp_path / "docs" / "a.txt").read_text(encoding="utf-8")

    deleted = await delete_file_tool({"path": "docs/b.txt"}, ctx)
    assert deleted["deleted"] is True
    assert deleted["type"] == "file"
    assert deleted["size"] == len("new file")
    assert not (tmp_path / "docs" / "b.txt").exists()

    for bad in ("../escape.txt", "/etc/passwd"):
        with pytest.raises(ToolError, match="当前工作区|其他工作区|非工作区"):
            await read_file_tool({"path": bad}, ctx)
        with pytest.raises(ToolError, match="当前工作区|其他工作区|非工作区"):
            await write_file_tool({"path": bad, "content": "x"}, ctx)
        with pytest.raises(ToolError, match="当前工作区|其他工作区|非工作区"):
            await delete_file_tool({"path": bad}, ctx)

    with pytest.raises(ToolError, match="根目录"):
        await delete_file_tool({"path": "."}, ctx)

    outside = tmp_path.parent / f"outside-{uuid.uuid4().hex}.txt"
    outside.write_text("keep", encoding="utf-8")
    try:
        inside_link = tmp_path / "docs" / "link.txt"
        inside_link.symlink_to(tmp_path / "docs" / "a.txt")
        with pytest.raises(ToolError, match="符号链接"):
            await delete_file_tool({"path": "docs/link.txt"}, ctx)
        assert inside_link.is_symlink()
        assert (tmp_path / "docs" / "a.txt").exists()

        outside_link = tmp_path / "docs" / "outside-link.txt"
        outside_link.symlink_to(outside)
        with pytest.raises(ToolError, match="当前工作区|其他工作区|非工作区"):
            await delete_file_tool({"path": "docs/outside-link.txt"}, ctx)
        assert outside_link.is_symlink()
        assert outside.read_text(encoding="utf-8") == "keep"

        (tmp_path / "docs" / "nested").mkdir()
        (tmp_path / "docs" / "nested" / "c.txt").write_text(
            "nested", encoding="utf-8"
        )
        deleted_dir = await delete_file_tool({"path": "docs"}, ctx)
        assert deleted_dir["deleted"] is True
        assert deleted_dir["type"] == "directory"
        assert deleted_dir["recursive"] is True
        assert not (tmp_path / "docs").exists()
        # Recursive delete removes the symlink entry but never its target.
        assert outside.read_text(encoding="utf-8") == "keep"
    finally:
        outside.unlink(missing_ok=True)

    (tmp_path / "readonly.txt").write_text("x", encoding="utf-8")
    readonly = ctx.model_copy(update={"workspace_writable": False})
    with pytest.raises(ToolError, match="只读"):
        await write_file_tool({"path": "readonly.txt", "content": "x"}, readonly)
    with pytest.raises(ToolError, match="只读"):
        await delete_file_tool({"path": "readonly.txt"}, readonly)

    no_workspace = ctx.model_copy(update={"workspace_path": None})
    with pytest.raises(ToolError, match="未绑定工作区"):
        await delete_file_tool({"path": "readonly.txt"}, no_workspace)

    replace_link = tmp_path / "replace-link.txt"
    replace_link.symlink_to(tmp_path / "readonly.txt")
    with pytest.raises(ToolError, match="符号链接"):
        await replace_in_file_tool(
            {"path": "replace-link.txt", "old": "x", "new": "y"}, ctx
        )


async def test_tool_service_resolves_conversation_workspace(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    from app.core.contracts import UserContext
    from app.modules.execution.models import AgentExecution
    from app.modules.tool.service import ToolService

    agent = await published_agent(client, admin)
    root = await create_root(client, admin)
    await grant_agent(client, admin, root["id"], agent["id"], "write")
    conversation = await client.post(
        f"{WORKSPACES}/agents/{agent['id']}/conversations",
        headers=admin,
        json={"title": "workspace", "root_id": root["id"]},
    )
    assert conversation.status_code == 201, conversation.text
    me = await client.get(f"{API}/auth/me", headers=admin)
    actor = UserContext(
        user_id=me.json()["id"], username="admin", is_superuser=True
    )
    execution = AgentExecution(
        agent_id=agent["id"],
        agent_version_id=agent["current_version_id"],
        agent_version=1,
        user_id=actor.user_id,
        conversation_id=conversation.json()["id"],
        mode="agent",
        status="failed",
        input_text="workspace",
    )
    db.add(execution)
    await db.commit()

    facts = await ToolService(db)._workspace_context(
        execution.id, agent["id"], actor
    )
    assert facts.path is not None
    assert Path(facts.path).name == root["id"]
    assert facts.writable is True

    revoked = await client.delete(
        f"{API}/file-roots/{root['id']}/permissions/{agent['id']}", headers=admin
    )
    assert revoked.status_code == 204, revoked.text
    facts = await ToolService(db)._workspace_context(
        execution.id, agent["id"], actor
    )
    assert facts.path is None
    assert facts.writable is False


async def test_execution_workspace_facts_reach_l0(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    from app.core.contracts import UserContext
    from app.modules.execution.models import AgentExecution
    from app.modules.runtime.context import render_platform_context
    from app.modules.workspace.service import WorkspaceService
    from tests.test_runtime import make_snapshot

    agent = await published_agent(client, admin)
    root = await create_root(client, admin)
    await grant_agent(client, admin, root["id"], agent["id"], "read")
    conversation = await client.post(
        f"{WORKSPACES}/agents/{agent['id']}/conversations",
        headers=admin,
        json={"title": "facts", "root_id": root["id"]},
    )
    assert conversation.status_code == 201, conversation.text
    me = await client.get(f"{API}/auth/me", headers=admin)
    actor = UserContext(user_id=me.json()["id"], username="admin", is_superuser=True)
    execution = AgentExecution(
        agent_id=agent["id"],
        agent_version_id=agent["current_version_id"],
        agent_version=1,
        user_id=actor.user_id,
        conversation_id=conversation.json()["id"],
        mode="agent",
        status="failed",
        input_text="workspace facts",
    )
    db.add(execution)
    await db.commit()
    execution_id = execution.id
    snapshot = make_snapshot(agent_id=agent["id"], agent_name=agent["name"])
    service = WorkspaceService(db)

    facts = await service.resolve_execution_workspace(actor, execution_id)
    assert facts.bound is True
    assert facts.path is not None
    assert Path(facts.path).name == root["id"]
    assert facts.writable is False
    readonly = render_platform_context(
        user=actor,
        execution_id=execution_id,
        snapshot=snapshot,
        workspace_path=facts.path,
        workspace_writable=facts.writable,
    )
    assert f"工作区={facts.path}" in readonly
    assert "可写=否" in readonly

    await db.rollback()
    revoked = await client.delete(
        f"{API}/file-roots/{root['id']}/permissions/{agent['id']}", headers=admin
    )
    assert revoked.status_code == 204, revoked.text
    await grant_agent(client, admin, root["id"], agent["id"], "write")

    facts = await service.resolve_execution_workspace(actor, execution_id)
    assert facts.path is not None
    assert facts.writable is True
    writable = render_platform_context(
        user=actor,
        execution_id=execution_id,
        snapshot=snapshot,
        workspace_path=facts.path,
        workspace_writable=facts.writable,
    )
    assert f"工作区={facts.path}" in writable
    assert "可写=是" in writable


async def test_execution_workspace_facts_fail_closed(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    from app.core.contracts import UserContext
    from app.modules.execution.models import AgentExecution
    from app.modules.runtime.context import render_platform_context
    from app.modules.workspace.service import WorkspaceService
    from tests.test_runtime import make_snapshot

    agent = await published_agent(client, admin)
    root = await create_root(client, admin)
    await grant_agent(client, admin, root["id"], agent["id"], "write")
    conversation = await client.post(
        f"{WORKSPACES}/agents/{agent['id']}/conversations",
        headers=admin,
        json={"title": "bound", "root_id": root["id"]},
    )
    assert conversation.status_code == 201, conversation.text
    unbound = await client.post(
        f"{WORKSPACES}/agents/{agent['id']}/conversations",
        headers=admin,
        json={"title": "unbound"},
    )
    assert unbound.status_code == 201, unbound.text
    me = await client.get(f"{API}/auth/me", headers=admin)
    actor = UserContext(user_id=me.json()["id"], username="admin", is_superuser=True)
    bound_execution = AgentExecution(
        agent_id=agent["id"],
        agent_version_id=agent["current_version_id"],
        agent_version=1,
        user_id=actor.user_id,
        conversation_id=conversation.json()["id"],
        mode="agent",
        status="failed",
        input_text="bound",
    )
    unbound_execution = AgentExecution(
        agent_id=agent["id"],
        agent_version_id=agent["current_version_id"],
        agent_version=1,
        user_id=actor.user_id,
        conversation_id=unbound.json()["id"],
        mode="agent",
        status="failed",
        input_text="unbound",
    )
    db.add_all([bound_execution, unbound_execution])
    await db.commit()
    bound_id = bound_execution.id
    unbound_id = unbound_execution.id
    snapshot = make_snapshot(agent_id=agent["id"], agent_name=agent["name"])
    service = WorkspaceService(db)

    # A legacy unbound conversation now resolves to the owner's personal root
    # on demand instead of failing closed.
    personal = await service.personal_root(actor)
    assert personal is not None
    facts = await service.resolve_execution_workspace(actor, unbound_id)
    assert facts.bound is True
    assert facts.personal is True
    assert facts.workspace_id == personal.id
    assert facts.path is not None
    assert Path(facts.path) == (
        Path(get_settings().storage_dir) / personal.storage_path
    )
    assert facts.writable is True
    missing = await service.resolve_execution_workspace(actor, "missing-execution")
    assert missing.path is None
    assert missing.writable is False
    unbound_text = render_platform_context(
        user=actor,
        execution_id=unbound_id,
        snapshot=snapshot,
        workspace_path=facts.path,
        workspace_writable=facts.writable,
    )
    assert "工作区=未采集" not in unbound_text
    assert f"工作区={facts.path}" in unbound_text
    assert "可写=是" in unbound_text
    assert root["id"] not in unbound_text

    # Cross-user reads are unbound even with a shared-root ACL grant; the
    # execution/conversation owner is the only principal allowed to resolve it.
    username, _headers, member_id = await create_user(client, admin)
    member = UserContext(user_id=member_id, username=username, roles=["user"])
    cross_user = await service.resolve_execution_workspace(member, bound_id)
    assert cross_user.path is None
    assert cross_user.writable is False
    shared = await client.post(
        f"{API}/permissions/grant",
        headers=admin,
        json={
            "resource_type": "file_root",
            "resource_id": root["id"],
            "subject_type": "user",
            "subject_id": member_id,
            "actions": ["read", "write"],
        },
    )
    assert shared.status_code == 201, shared.text
    await db.rollback()
    cross_user = await service.resolve_execution_workspace(member, bound_id)
    assert cross_user.path is None
    assert cross_user.writable is False
    cross_text = render_platform_context(
        user=member,
        execution_id=bound_id,
        snapshot=snapshot,
        workspace_path=cross_user.path,
        workspace_writable=cross_user.writable,
    )
    assert "工作区=未采集" in cross_text
    assert root["id"] not in cross_text

    revoked = await client.delete(
        f"{API}/file-roots/{root['id']}/permissions/{agent['id']}", headers=admin
    )
    assert revoked.status_code == 204, revoked.text
    await db.rollback()
    facts = await service.resolve_execution_workspace(actor, bound_id)
    assert facts.path is None
    assert facts.writable is False


async def test_agent_can_modify_files_in_selected_workspace(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    script = [
        {
            "tool_calls": [
                {
                    "name": "platform_write_file",
                    "arguments": {"path": "notes/result.txt", "content": "written by agent"},
                }
            ]
        },
        {"content": "已写入"},
    ]
    provider = await client.post(
        f"{API}/model-providers",
        headers=admin,
        json={"name": unique_name("file-provider"), "provider_type": "mock"},
    )
    assert provider.status_code == 201, provider.text
    config = await client.post(
        f"{API}/model-configs",
        headers=admin,
        json={
            "name": unique_name("file-config"),
            "provider_id": provider.json()["id"],
            "model_name": "mock-agent",
            "capabilities": {"supports_tools": True},
            "extra": {"script": script},
        },
    )
    assert config.status_code == 201, config.text
    prompt_bundle = await create_prompt(client, admin)
    agent = await create_agent(
        client,
        admin,
        config_id=config.json()["id"],
        prompt_id=prompt_bundle["prompt"]["id"],
        tools=["platform_list_files", "platform_read_file", "platform_write_file"],
        approval_risk_levels=["low"],
    )
    published = await client.post(f"{API}/agents/{agent['id']}/publish", headers=admin)
    assert published.status_code == 200, published.text
    root = await create_root(client, admin)
    await grant_agent(client, admin, root["id"], agent["id"], "write")
    conversation = await client.post(
        f"{WORKSPACES}/agents/{agent['id']}/conversations",
        headers=admin,
        json={"title": "local edit", "root_id": root["id"]},
    )
    assert conversation.status_code == 201, conversation.text

    execution = await client.post(
        f"{API}/executions",
        headers=admin,
        json={
            "agent_id": agent["id"],
            "root_id": root["id"],
            "conversation_id": conversation.json()["id"],
            "input": "请创建 notes/result.txt",
        },
    )
    assert execution.status_code == 201, execution.text
    await wait_for_status(
        client, admin, execution.json()["id"], {"waiting_approval"}
    )
    _, approver_headers, _ = await create_user(client, admin, role="admin")
    approvals = await client.get(
        f"{API}/approvals",
        headers=approver_headers,
        params={"execution_id": execution.json()["id"]},
    )
    assert approvals.status_code == 200, approvals.text
    pending = [row for row in approvals.json() if row["status"] == "pending"]
    assert pending, approvals.text
    approved = await client.post(
        f"{API}/approvals/{pending[0]['id']}/approve",
        headers=approver_headers,
        json={"comment": "test approval"},
    )
    assert approved.status_code == 200, approved.text

    detail = await wait_for_execution(client, admin, execution.json()["id"], timeout=20)
    assert detail["status"] == "completed", detail

    target = (
        Path(get_settings().storage_dir)
        / "file_roots"
        / root["id"]
        / "notes"
        / "result.txt"
    )
    assert target.read_text(encoding="utf-8") == "written by agent"


async def test_agent_can_delete_files_in_selected_workspace(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    script = [
        {
            "tool_calls": [
                {
                    "name": "platform_delete_file",
                    "arguments": {"path": "notes"},
                }
            ]
        },
        {"content": "已删除"},
    ]
    provider = await client.post(
        f"{API}/model-providers",
        headers=admin,
        json={"name": unique_name("delete-provider"), "provider_type": "mock"},
    )
    assert provider.status_code == 201, provider.text
    config = await client.post(
        f"{API}/model-configs",
        headers=admin,
        json={
            "name": unique_name("delete-config"),
            "provider_id": provider.json()["id"],
            "model_name": "mock-agent",
            "capabilities": {"supports_tools": True},
            "extra": {"script": script},
        },
    )
    assert config.status_code == 201, config.text
    prompt_bundle = await create_prompt(client, admin)
    agent = await create_agent(
        client,
        admin,
        config_id=config.json()["id"],
        prompt_id=prompt_bundle["prompt"]["id"],
        tools=["platform_list_files", "platform_read_file", "platform_delete_file"],
        approval_risk_levels=["low"],
    )
    published = await client.post(f"{API}/agents/{agent['id']}/publish", headers=admin)
    assert published.status_code == 200, published.text
    root = await create_root(client, admin)
    await grant_agent(client, admin, root["id"], agent["id"], "write")
    uploaded = await upload(
        client, admin, agent["id"], root["id"], "notes/old.txt", b"delete me"
    )
    assert uploaded.status_code == 201, uploaded.text
    nested = await upload(
        client, admin, agent["id"], root["id"], "notes/sub/keep.txt", b"nested"
    )
    assert nested.status_code == 201, nested.text
    conversation = await client.post(
        f"{WORKSPACES}/agents/{agent['id']}/conversations",
        headers=admin,
        json={"title": "local delete", "root_id": root["id"]},
    )
    assert conversation.status_code == 201, conversation.text

    execution = await client.post(
        f"{API}/executions",
        headers=admin,
        json={
            "agent_id": agent["id"],
            "root_id": root["id"],
            "conversation_id": conversation.json()["id"],
            "input": "请递归删除 notes 目录",
        },
    )
    assert execution.status_code == 201, execution.text
    await wait_for_status(
        client, admin, execution.json()["id"], {"waiting_approval"}
    )
    _, approver_headers, _ = await create_user(client, admin, role="admin")
    approvals = await client.get(
        f"{API}/approvals",
        headers=approver_headers,
        params={"execution_id": execution.json()["id"]},
    )
    assert approvals.status_code == 200, approvals.text
    pending = [row for row in approvals.json() if row["status"] == "pending"]
    assert pending, approvals.text
    approved = await client.post(
        f"{API}/approvals/{pending[0]['id']}/approve",
        headers=approver_headers,
        json={"comment": "test delete approval"},
    )
    assert approved.status_code == 200, approved.text

    detail = await wait_for_execution(client, admin, execution.json()["id"], timeout=20)
    assert detail["status"] == "completed", detail

    target = Path(get_settings().storage_dir) / "file_roots" / root["id"] / "notes"
    assert not target.exists()


async def wait_for_status(
    client: AsyncClient,
    headers: dict[str, str],
    execution_id: str,
    statuses: set[str],
    timeout: float = 10.0,
) -> dict:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    status = "unknown"
    while loop.time() < deadline:
        response = await client.get(f"{API}/executions/{execution_id}", headers=headers)
        assert response.status_code == 200, response.text
        detail = response.json()
        status = detail["status"]
        if status in statuses:
            return detail
        await asyncio.sleep(0.05)
    raise AssertionError(f"execution {execution_id} stayed {status}, wanted {statuses}")


async def test_delete_conversation_is_owner_scoped(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    agent = await published_agent(client, admin, required_permissions=[])
    base = f"{WORKSPACES}/agents/{agent['id']}/conversations"
    created = await client.post(base, headers=admin, json={"title": "delete me"})
    assert created.status_code == 201, created.text
    conversation = created.json()

    _, member_headers, _ = await create_user(client, admin)
    denied = await client.delete(f"{base}/{conversation['id']}", headers=member_headers)
    assert denied.status_code in {403, 404}, denied.text
    still_there = await client.get(f"{base}/{conversation['id']}", headers=admin)
    assert still_there.status_code == 200, still_there.text

    deleted = await client.delete(f"{base}/{conversation['id']}", headers=admin)
    assert deleted.status_code == 204, deleted.text
    gone = await client.get(f"{base}/{conversation['id']}", headers=admin)
    assert gone.status_code == 404, gone.text
    listed = await client.get(base, headers=admin)
    assert conversation["id"] not in {row["id"] for row in listed.json()}
