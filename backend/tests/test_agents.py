from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ConflictError
from app.modules.agent.models import Agent, AgentVersion  # noqa: F401  (create_all)
from app.modules.agent.service import AgentService
from app.modules.prompt.models import Prompt, PromptVersion  # noqa: F401  (create_all)
from app.modules.runtime.platform_prompt import (
    PLATFORM_KERNEL_PROMPT,
    PLATFORM_KERNEL_VERSION,
)

AGENTS = "/api/v1/agents"
PROMPTS = "/api/v1/prompts"


def unique_name(prefix: str) -> str:
    return f"{prefix}-{uuid4().hex[:10]}"


async def login(client: AsyncClient, username: str, password: str) -> dict[str, str]:
    response = await client.post(
        "/api/v1/auth/login", json={"username": username, "password": password}
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


async def create_user(
    client: AsyncClient,
    admin: dict[str, str],
    *,
    role: str = "user",
    password: str = "user-pass-123",
) -> tuple[str, dict[str, str], str]:
    username = unique_name(f"user-{role}")
    created = await client.post(
        "/api/v1/users",
        headers=admin,
        json={
            "username": username,
            "password": password,
            "display_name": username,
            "role_names": [role],
        },
    )
    assert created.status_code == 201, created.text
    headers = await login(client, username, password)
    return username, headers, created.json()["id"]


async def create_model_config(
    client: AsyncClient, admin: dict[str, str], *, supports_tools: bool = True
) -> str:
    provider = await client.post(
        "/api/v1/model-providers",
        headers=admin,
        json={"name": unique_name("provider"), "provider_type": "mock"},
    )
    assert provider.status_code == 201, provider.text
    config = await client.post(
        "/api/v1/model-configs",
        headers=admin,
        json={
            "name": unique_name("config"),
            "provider_id": provider.json()["id"],
            "model_name": "mock-agent",
            "capabilities": {"supports_tools": supports_tools},
        },
    )
    assert config.status_code == 201, config.text
    return config.json()["id"]


async def create_prompt(
    client: AsyncClient,
    admin: dict[str, str],
    *,
    system_prompt: str = "You are a {{department}} analyst.",
    task_prompt: str = "Analyze the request.",
    tool_instructions: str = "",
    variables: list[dict] | None = None,
) -> dict:
    prompt = await client.post(
        PROMPTS, headers=admin, json={"name": unique_name("prompt")}
    )
    assert prompt.status_code == 201, prompt.text
    version = await client.post(
        f"{PROMPTS}/{prompt.json()['id']}/versions",
        headers=admin,
        json={
            "system_prompt": system_prompt,
            "task_prompt": task_prompt,
            "tool_instructions": tool_instructions,
            "variables": variables
            if variables is not None
            else [{"name": "department", "required": True, "default": ""}],
        },
    )
    assert version.status_code == 201, version.text
    return {"prompt": prompt.json(), "version": version.json()}


def agent_config(
    *,
    config_id: str,
    prompt_id: str,
    prompt_variables: dict[str, str] | None = None,
    tools: list[str] | None = None,
    skill_names: list[str] | None = None,
    temperature: float = 0.1,
    thinking_level: str = "auto",
    thinking_budget_tokens: int | None = None,
    mode: str = "agent",
    strategy: str = "direct",
    plan_max_steps: int = 3,
    approval_risk_levels: list[str] | None = None,
    required_permissions: list[str] | None = None,
    allowed_roles: list[str] | None = None,
) -> dict:
    return {
        "model": {
            "config_id": config_id,
            "temperature": temperature,
            "max_tokens": 1024,
            "top_p": 0.9,
            "thinking_level": thinking_level,
            "thinking_budget_tokens": thinking_budget_tokens,
        },
        "prompt": {
            "prompt_id": prompt_id,
            "variables": {"department": "finance"}
            if prompt_variables is None
            else prompt_variables,
        },
        "tools": tools or [],
        "skill_names": skill_names or [],
        "execution": {
            "mode": mode,
            "strategy": strategy,
            "plan_max_steps": plan_max_steps,
            "max_iterations": 6,
            "timeout_seconds": 300,
            "approval_risk_levels": approval_risk_levels or ["high", "critical"],
            "streaming": True,
        },
        "permissions": {
            "required_permissions": ["agents:read"]
            if required_permissions is None
            else required_permissions,
            # Only the two supported platform roles are valid audiences.
            "allowed_roles": [] if allowed_roles is None else allowed_roles,
        },
        "metadata": {"team": "audit"},
    }


async def create_agent(
    client: AsyncClient,
    headers: dict[str, str],
    *,
    config_id: str,
    prompt_id: str,
    **config_overrides,
) -> dict:
    response = await client.post(
        AGENTS,
        headers=headers,
        json={
            "name": unique_name("agent"),
            "description": "agent under test",
            "config": agent_config(
                config_id=config_id, prompt_id=prompt_id, **config_overrides
            ),
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


async def test_agent_publish_and_version_immutability(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    config_id = await create_model_config(client, admin)
    prompt_bundle = await create_prompt(client, admin)
    agent = await create_agent(
        client, admin, config_id=config_id, prompt_id=prompt_bundle["prompt"]["id"]
    )
    agent_id = agent["id"]
    assert agent["status"] == "draft"
    assert agent["owner_id"]

    validation = await client.post(f"{AGENTS}/{agent_id}/validate", headers=admin)
    assert validation.status_code == 200, validation.text
    assert validation.json()["valid"] is True, validation.json()

    published = await client.post(f"{AGENTS}/{agent_id}/publish", headers=admin)
    assert published.status_code == 200, published.text
    published_body = published.json()
    assert published_body["status"] == "published"
    assert published_body["current_version"] == 1
    assert published_body["current_version_id"]
    assert published_body["published_at"] is not None

    versions = await client.get(f"{AGENTS}/{agent_id}/versions", headers=admin)
    assert versions.status_code == 200
    first_version = versions.json()[0]
    assert first_version["version"] == 1
    assert first_version["snapshot"]["system_prompt"] == "You are a finance analyst."
    assert first_version["snapshot"]["agent_id"] == agent_id
    assert first_version["snapshot"]["mode"] == "agent"
    assert first_version["snapshot"]["strategy"] == "direct"
    assert first_version["snapshot"]["plan_max_steps"] == 3
    assert first_version["snapshot"]["prompt_variables"] == {"department": "finance"}
    assert first_version["snapshot"]["max_iterations"] == 6
    assert first_version["snapshot"]["model"]["config_id"] == config_id
    assert first_version["snapshot"]["model"]["temperature"] == 0.1
    assert first_version["snapshot"]["model"]["thinking_level"] == "auto"
    assert first_version["snapshot"]["model"]["thinking_budget_tokens"] is None
    assert published_body["current_version_id"] == first_version["id"]

    snapshot = await AgentService(db).load_published(agent_id)
    assert snapshot.version == 1
    assert snapshot.system_prompt == "You are a finance analyst."

    updated = await client.put(
        f"{AGENTS}/{agent_id}",
        headers=admin,
        json={
            "config": agent_config(
                config_id=config_id,
                prompt_id=prompt_bundle["prompt"]["id"],
                prompt_variables={"department": "risk"},
                temperature=0.7,
            )
        },
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["current_version"] == 1
    assert updated.json()["draft_config"]["model"]["temperature"] == 0.7

    versions_after_edit = await client.get(f"{AGENTS}/{agent_id}/versions", headers=admin)
    assert versions_after_edit.json()[0] == first_version

    second = await client.post(f"{AGENTS}/{agent_id}/publish", headers=admin)
    assert second.status_code == 200, second.text
    assert second.json()["current_version"] == 2

    versions = (await client.get(f"{AGENTS}/{agent_id}/versions", headers=admin)).json()
    assert [item["version"] for item in versions] == [1, 2]
    assert versions[0]["snapshot"]["system_prompt"] == "You are a finance analyst."
    pinned = await AgentService(db).load_version(agent_id, first_version["id"])
    assert pinned.version == 1
    assert pinned.model.temperature == 0.1
    assert (await AgentService(db).load_published(agent_id)).version == 2
    assert versions[1]["snapshot"]["system_prompt"] == "You are a risk analyst."
    assert versions[1]["config"]["model"]["temperature"] == 0.7

    disabled = await client.post(f"{AGENTS}/{agent_id}/disable", headers=admin)
    assert disabled.status_code == 200, disabled.text
    assert disabled.json()["status"] == "disabled"
    with pytest.raises(ConflictError):
        await AgentService(db).load_published(agent_id)


async def test_two_agents_can_publish_the_same_skill_with_its_required_tools(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession, tmp_path: Path
) -> None:
    name = unique_name("shared-skill")
    (tmp_path / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: Reads a document\nversion: 1.0.0\n"
        "required_tools: [platform_read_artifact, platform_parse_artifact]\n---\nRead it.",
        encoding="utf-8",
    )
    installed = await client.post(
        "/api/v1/skills/install", headers=admin, json={"source": str(tmp_path), "enable": True}
    )
    assert installed.status_code == 200, installed.text
    config_id = await create_model_config(client, admin)
    prompt = await create_prompt(client, admin)
    config = agent_config(config_id=config_id, prompt_id=prompt["prompt"]["id"])
    config["skill_names"] = [name]
    snapshots = []
    for _ in range(2):
        created = await client.post(
            AGENTS, headers=admin, json={"name": unique_name("agent"), "config": config}
        )
        assert created.status_code == 201, created.text
        agent_id = created.json()["id"]
        valid = await client.post(f"{AGENTS}/{agent_id}/validate", headers=admin)
        assert valid.json()["valid"], valid.text
        published = await client.post(f"{AGENTS}/{agent_id}/publish", headers=admin)
        assert published.status_code == 200, published.text
        assert published.json()["draft_config"]["tools"] == []
        snapshots.append(await AgentService(db).load_published(agent_id))
    for snapshot in snapshots:
        assert snapshot.tool_names == ["platform_read_artifact", "platform_parse_artifact"]
        assert set(snapshot.tool_versions) == set(snapshot.tool_names)
        assert snapshot.skill_versions[name] == snapshots[0].skill_versions[name]
    skill_id = installed.json()[0]["id"]
    bindings = await client.get(f"/api/v1/skills/{skill_id}/bindings", headers=admin)
    assert {item["agent_id"] for item in bindings.json()} == {s.agent_id for s in snapshots}

    # Losing access to the required tools blocks a subsequent publication.
    from app.modules.permission.service import PermissionService

    async def no_tools(names, actor):
        return []

    owner = await PermissionService(db).load_context(snapshots[0].owner_id)
    result = await AgentService(db, tool_catalog=no_tools).validate(snapshots[0].agent_id, owner)
    assert not result.valid
    assert any("platform_parse_artifact" in error for error in result.errors)


async def test_agent_validation_rejects_invalid_configuration(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    config_id = await create_model_config(client, admin)
    prompt_bundle = await create_prompt(client, admin)
    prompt_id = prompt_bundle["prompt"]["id"]

    missing_variable = await create_agent(
        client,
        admin,
        config_id=config_id,
        prompt_id=prompt_id,
        prompt_variables={},
    )
    validation = await client.post(
        f"{AGENTS}/{missing_variable['id']}/validate", headers=admin
    )
    assert validation.status_code == 200
    assert validation.json()["valid"] is False
    assert any("Missing required prompt variables" in e for e in validation.json()["errors"])
    publish = await client.post(f"{AGENTS}/{missing_variable['id']}/publish", headers=admin)
    assert publish.status_code == 422, publish.text

    missing_tool = await create_agent(
        client,
        admin,
        config_id=config_id,
        prompt_id=prompt_id,
        tools=["tool-that-does-not-exist"],
    )
    validation = await client.post(f"{AGENTS}/{missing_tool['id']}/validate", headers=admin)
    assert validation.status_code == 200, validation.text
    assert validation.json()["valid"] is False
    assert any("tool-that-does-not-exist" in e for e in validation.json()["errors"])
    publish = await client.post(f"{AGENTS}/{missing_tool['id']}/publish", headers=admin)
    assert publish.status_code == 422, publish.text

    workflow_mode = await client.post(
        AGENTS,
        headers=admin,
        json={
            "name": unique_name("workflow-agent"),
            "config": agent_config(
                config_id=config_id, prompt_id=prompt_id, mode="workflow"
            ),
        },
    )
    assert workflow_mode.status_code == 201, workflow_mode.text
    workflow_validation = await client.post(
        f"{AGENTS}/{workflow_mode.json()['id']}/validate", headers=admin
    )
    assert workflow_validation.status_code == 200
    assert workflow_validation.json()["valid"] is False
    assert any("workflow_id" in e for e in workflow_validation.json()["errors"])
    workflow_publish = await client.post(
        f"{AGENTS}/{workflow_mode.json()['id']}/publish", headers=admin
    )
    assert workflow_publish.status_code == 422, workflow_publish.text

    bad_risk = await client.post(
        AGENTS,
        headers=admin,
        json={
            "name": unique_name("risk-agent"),
            "config": agent_config(
                config_id=config_id,
                prompt_id=prompt_id,
                approval_risk_levels=["extreme"],
            ),
        },
    )
    assert bad_risk.status_code == 422, bad_risk.text

    unknown_model = await create_agent(
        client, admin, config_id="missing-model-config", prompt_id=prompt_id
    )
    validation = await client.post(f"{AGENTS}/{unknown_model['id']}/validate", headers=admin)
    assert validation.json()["valid"] is False
    assert any("Model configuration" in e for e in validation.json()["errors"])

    legacy_roles = await create_agent(
        client, admin, config_id=config_id, prompt_id=prompt_id,
        allowed_roles=["developer"],
    )
    validation = await client.post(
        f"{AGENTS}/{legacy_roles['id']}/validate", headers=admin
    )
    assert validation.status_code == 200, validation.text
    assert validation.json()["valid"] is False
    assert any(
        "allowed_roles only supports admin/user" in error
        for error in validation.json()["errors"]
    )
    publish = await client.post(
        f"{AGENTS}/{legacy_roles['id']}/publish", headers=admin
    )
    assert publish.status_code == 422, publish.text


async def test_agent_permissions_and_ownership(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    config_id = await create_model_config(client, admin)
    prompt_bundle = await create_prompt(client, admin)
    prompt_id = prompt_bundle["prompt"]["id"]

    # Plain users have no agents:write, so they cannot create or manage agents.
    _, member, _ = await create_user(client, admin)
    member_create = await client.post(
        AGENTS,
        headers=member,
        json={
            "name": unique_name("member-agent"),
            "config": agent_config(config_id=config_id, prompt_id=prompt_id),
        },
    )
    assert member_create.status_code == 403, member_create.text

    # Agent management is an administrator capability; ownership still scopes
    # which administrator may change or publish the agent.
    _, owner, _ = await create_user(client, admin, role="admin")
    _, collaborator, _ = await create_user(client, admin, role="admin")
    agent = await create_agent(
        client, owner, config_id=config_id, prompt_id=prompt_id
    )

    other_publish = await client.post(f"{AGENTS}/{agent['id']}/publish", headers=collaborator)
    assert other_publish.status_code == 403, other_publish.text
    other_update = await client.put(
        f"{AGENTS}/{agent['id']}",
        headers=collaborator,
        json={"description": "hijacked"},
    )
    assert other_update.status_code == 403, other_update.text

    owner_publish = await client.post(f"{AGENTS}/{agent['id']}/publish", headers=owner)
    assert owner_publish.status_code == 200, owner_publish.text

    # A different administrator is not the owner and holds no resource ACL.
    admin_publish = await client.post(f"{AGENTS}/{agent['id']}/publish", headers=admin)
    assert admin_publish.status_code == 403, admin_publish.text
    admin_read = await client.get(f"{AGENTS}/{agent['id']}", headers=admin)
    assert admin_read.status_code == 200, admin_read.text

    collaborator_id = (
        await client.get("/api/v1/auth/me", headers=collaborator)
    ).json()["id"]
    grant = await client.post(
        "/api/v1/permissions/grant",
        headers=owner,
        json={
            "resource_type": "agent",
            "resource_id": agent["id"],
            "subject_type": "user",
            "subject_id": collaborator_id,
            "actions": ["write", "publish"],
        },
    )
    assert grant.status_code == 201, grant.text
    granted_update = await client.put(
        f"{AGENTS}/{agent['id']}",
        headers=collaborator,
        json={"description": "granted collaborator"},
    )
    assert granted_update.status_code == 200, granted_update.text
    granted_publish = await client.post(f"{AGENTS}/{agent['id']}/publish", headers=collaborator)
    assert granted_publish.status_code == 200, granted_publish.text
    assert granted_publish.json()["current_version"] == 2

    # Plain users do not hold agents:read either, so both detail and publish
    # are denied before resource ACLs are even considered.
    member_read = await client.get(f"{AGENTS}/{agent['id']}", headers=member)
    assert member_read.status_code == 403, member_read.text
    member_publish = await client.post(f"{AGENTS}/{agent['id']}/publish", headers=member)
    assert member_publish.status_code == 403

    listing = await client.get(AGENTS, headers=owner)
    assert listing.status_code == 200
    assert any(item["id"] == agent["id"] for item in listing.json())


async def test_system_preview_composes_kernel_and_developer_layers(
    client: AsyncClient, admin: dict[str, str], tmp_path: Path
) -> None:
    skill_name = unique_name("preview-skill")
    (tmp_path / "SKILL.md").write_text(
        f"---\nname: {skill_name}\ndescription: Preview skill\nversion: 1.2.3\n---\nInstructions.",
        encoding="utf-8",
    )
    installed = await client.post(
        "/api/v1/skills/install", headers=admin, json={"source": str(tmp_path), "enable": True}
    )
    assert installed.status_code == 200, installed.text
    installed_skill = installed.json()[0]

    config_id = await create_model_config(client, admin)
    prompt_bundle = await create_prompt(
        client,
        admin,
        system_prompt="You are a {{department}} analyst.",
        task_prompt="Summarize the evidence.",
        tool_instructions="Prefer read-only tools.",
    )
    _, owner, _ = await create_user(client, admin, role="admin")
    agent = await create_agent(
        client,
        owner,
        config_id=config_id,
        prompt_id=prompt_bundle["prompt"]["id"],
        skill_names=[skill_name],
    )

    response = await client.get(f"{AGENTS}/{agent['id']}/system-preview", headers=owner)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["preview_kind"] == "composition"
    assert "组成预览" in body["notice"]
    assert body["kernel_version"] == PLATFORM_KERNEL_VERSION
    assert body["kernel_prompt"] == PLATFORM_KERNEL_PROMPT
    assert body["prompt_available"] is True
    assert body["prompt_error"] is None
    assert body["prompt_id"] == prompt_bundle["prompt"]["id"]
    assert body["prompt_version_id"] == prompt_bundle["version"]["id"]
    assert body["prompt_version"] == prompt_bundle["version"]["version"]
    assert body["system_prompt"] == "You are a finance analyst."
    assert body["task_prompt"] == "Summarize the evidence."
    assert body["tool_instructions"] == "Prefer read-only tools."
    assert body["skills"] == [
        {
            "name": skill_name,
            "version": installed_skill["current_version"],
            "declared_version": "1.2.3",
            "available": True,
        }
    ]

    compiled = body["compiled_preview"]
    assert compiled.startswith(PLATFORM_KERNEL_PROMPT)
    kernel_index = compiled.index(PLATFORM_KERNEL_PROMPT)
    developer_index = compiled.index("You are a finance analyst.")
    assert kernel_index < developer_index
    assert "Summarize the evidence." in compiled
    assert "Prefer read-only tools." in compiled


async def test_system_preview_enforces_agent_resource_access(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    config_id = await create_model_config(client, admin)
    prompt_bundle = await create_prompt(client, admin)
    _, owner_headers, _ = await create_user(client, admin, role="admin")
    _, other_admin, _ = await create_user(client, admin, role="admin")
    agent = await create_agent(
        client, owner_headers, config_id=config_id, prompt_id=prompt_bundle["prompt"]["id"]
    )

    # A different administrator has agents:read but no implicit ownership.
    forbidden = await client.get(f"{AGENTS}/{agent['id']}/system-preview", headers=other_admin)
    assert forbidden.status_code == 403, forbidden.text

    owner = await client.get(f"{AGENTS}/{agent['id']}/system-preview", headers=owner_headers)
    assert owner.status_code == 200, owner.text
    unrelated = await client.get(f"{AGENTS}/{agent['id']}/system-preview", headers=admin)
    assert unrelated.status_code == 403, unrelated.text


async def test_system_preview_handles_missing_or_unpublished_prompt(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    config_id = await create_model_config(client, admin)
    missing_prompt = await create_agent(
        client, admin, config_id=config_id, prompt_id="missing-prompt-id"
    )
    missing = await client.get(
        f"{AGENTS}/{missing_prompt['id']}/system-preview", headers=admin
    )
    assert missing.status_code == 200, missing.text
    missing_body = missing.json()
    assert missing_body["prompt_available"] is False
    assert "Prompt not found" in (missing_body["prompt_error"] or "")
    assert missing_body["system_prompt"] == ""
    assert missing_body["compiled_preview"] == PLATFORM_KERNEL_PROMPT

    draft_prompt = await client.post(
        PROMPTS, headers=admin, json={"name": unique_name("unpublished-prompt")}
    )
    assert draft_prompt.status_code == 201, draft_prompt.text
    unpublished_agent = await create_agent(
        client, admin, config_id=config_id, prompt_id=draft_prompt.json()["id"]
    )
    unpublished = await client.get(
        f"{AGENTS}/{unpublished_agent['id']}/system-preview", headers=admin
    )
    assert unpublished.status_code == 200, unpublished.text
    unpublished_body = unpublished.json()
    assert unpublished_body["prompt_available"] is False
    assert "no published version" in (unpublished_body["prompt_error"] or "")
    assert unpublished_body["compiled_preview"] == PLATFORM_KERNEL_PROMPT


async def test_agent_can_publish_without_model_binding(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    prompt_bundle = await create_prompt(client, admin)
    config = agent_config(
        config_id="unused", prompt_id=prompt_bundle["prompt"]["id"]
    )
    config.pop("model")
    created = await client.post(
        AGENTS,
        headers=admin,
        json={
            "name": unique_name("agent-no-model"),
            "description": "model selected per conversation",
            "config": config,
        },
    )
    assert created.status_code == 201, created.text
    agent_id = created.json()["id"]

    validation = await client.post(f"{AGENTS}/{agent_id}/validate", headers=admin)
    assert validation.status_code == 200, validation.text
    assert validation.json()["valid"] is True, validation.json()
    assert any("no model binding" in warning for warning in validation.json()["warnings"])

    published = await client.post(f"{AGENTS}/{agent_id}/publish", headers=admin)
    assert published.status_code == 200, published.text
    versions = await client.get(f"{AGENTS}/{agent_id}/versions", headers=admin)
    assert versions.status_code == 200
    snapshot = versions.json()[0]["snapshot"]
    assert snapshot["model"]["config_id"] is None
