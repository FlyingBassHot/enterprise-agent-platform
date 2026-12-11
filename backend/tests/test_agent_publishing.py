from __future__ import annotations

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.contracts import UserContext
from app.core.exceptions import ConflictError, NotFoundError, PermissionDeniedError
from app.modules.agent.models import Agent, AgentVersion, UserAgentPermission  # noqa: F401
from app.modules.agent.schemas import AgentLimits
from app.modules.agent.service import AgentService
from app.modules.permission.service import PermissionService
from tests.test_agents import (
    AGENTS,
    agent_config,
    create_model_config,
    create_prompt,
    create_user,
    unique_name,
)

AVAILABLE = f"{AGENTS}/available"
ME = "/api/v1/auth/me"


async def create_publishable_agent(
    client: AsyncClient,
    headers: dict[str, str],
    *,
    config_id: str,
    prompt_id: str,
    display_name: str = "Ops Copilot",
    avatar: str = "avatars/ops.png",
    **config_overrides,
) -> dict:
    """Agent whose snapshot imposes no extra permission, so plain users can use it."""

    config = agent_config(config_id=config_id, prompt_id=prompt_id, **config_overrides)
    config["permissions"] = {"required_permissions": [], "allowed_roles": []}
    response = await client.post(
        AGENTS,
        headers=headers,
        json={
            "name": unique_name("publish-agent"),
            "description": "agent publishing test",
            "display_name": display_name,
            "avatar": avatar,
            "config": config,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


async def publish_agent(
    client: AsyncClient, headers: dict[str, str], agent_id: str, **options
) -> dict:
    response = await client.post(
        f"{AGENTS}/{agent_id}/publish", headers=headers, json=options or None
    )
    assert response.status_code == 200, response.text
    return response.json()


async def available_ids(client: AsyncClient, headers: dict[str, str]) -> set[str]:
    response = await client.get(AVAILABLE, headers=headers)
    assert response.status_code == 200, response.text
    return {item["id"] for item in response.json()}


async def actor_context(db: AsyncSession, user_id: str) -> UserContext:
    # Drop any open read snapshot so committed API writes are visible.
    await db.rollback()
    return await PermissionService(db).load_context(user_id)


async def reusable_agent(client: AsyncClient, headers: dict[str, str]) -> dict:
    config_id = await create_model_config(client, headers)
    prompt_bundle = await create_prompt(client, headers)
    return await create_publishable_agent(
        client, headers, config_id=config_id, prompt_id=prompt_bundle["prompt"]["id"]
    )


async def test_publish_options_persist_and_are_exposed(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    agent = await reusable_agent(client, admin)
    agent_id = agent["id"]
    assert agent["display_name"] == "Ops Copilot"
    assert agent["avatar"] == "avatars/ops.png"
    assert agent["visibility"] == "all"
    assert agent["max_concurrency"] == 4
    assert agent["max_queue_size"] == 20

    published = await publish_agent(
        client,
        admin,
        agent_id,
        visibility="selected",
        max_concurrency=2,
        max_queue_size=5,
    )
    assert published["status"] == "published"
    assert published["visibility"] == "selected"
    assert published["max_concurrency"] == 2
    assert published["max_queue_size"] == 5

    # Publishing again without a body keeps the stored publishing options.
    republished = await publish_agent(client, admin, agent_id)
    assert republished["current_version"] == 2
    assert republished["visibility"] == "selected"
    assert republished["max_concurrency"] == 2

    updated = await client.put(
        f"{AGENTS}/{agent_id}",
        headers=admin,
        json={"display_name": "Finance Copilot", "avatar": "avatars/finance.png"},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["display_name"] == "Finance Copilot"
    assert updated.json()["avatar"] == "avatars/finance.png"

    admin_id = (await client.get(ME, headers=admin)).json()["id"]
    actor = await actor_context(db, admin_id)
    limits_out = await AgentService(db).set_limits(
        agent_id, AgentLimits(max_concurrency=8, max_queue_size=50), actor
    )
    assert limits_out.max_concurrency == 8
    assert limits_out.max_queue_size == 50
    reread = (await client.get(f"{AGENTS}/{agent_id}", headers=admin)).json()
    assert reread["max_concurrency"] == 8
    assert reread["max_queue_size"] == 50


async def test_selected_visibility_requires_explicit_grant(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    agent = await reusable_agent(client, admin)
    agent_id = agent["id"]
    await publish_agent(client, admin, agent_id, visibility="selected")

    _, alice_headers, alice_id = await create_user(client, admin, role="user")
    _, bob_headers, _ = await create_user(client, admin, role="user")

    assert agent_id not in await available_ids(client, alice_headers)
    assert agent_id not in await available_ids(client, bob_headers)
    # Superusers bypass the visibility filter but not the published check.
    assert agent_id in await available_ids(client, admin)

    alice = await actor_context(db, alice_id)
    with pytest.raises(PermissionDeniedError):
        await AgentService(db).load_usable_agent(agent_id, alice)

    granted = await client.put(f"{AGENTS}/{agent_id}/access/{alice_id}", headers=admin)
    assert granted.status_code == 200, granted.text
    assert granted.json()["user_id"] == alice_id
    assert granted.json()["agent_id"] == agent_id
    assert granted.json()["granted_by"]

    access = await client.get(f"{AGENTS}/{agent_id}/access", headers=admin)
    assert access.status_code == 200
    assert [item["user_id"] for item in access.json()] == [alice_id]

    assert agent_id in await available_ids(client, alice_headers)
    assert agent_id not in await available_ids(client, bob_headers)
    alice = await actor_context(db, alice_id)
    usable, snapshot = await AgentService(db).load_usable_agent(agent_id, alice)
    assert usable.id == agent_id
    assert snapshot.version == 1

    # Granting twice keeps a single row.
    again = await client.put(f"{AGENTS}/{agent_id}/access/{alice_id}", headers=admin)
    assert again.status_code == 200, again.text
    access = await client.get(f"{AGENTS}/{agent_id}/access", headers=admin)
    assert len(access.json()) == 1

    revoked = await client.delete(f"{AGENTS}/{agent_id}/access/{alice_id}", headers=admin)
    assert revoked.status_code == 204
    assert (
        await client.delete(f"{AGENTS}/{agent_id}/access/{alice_id}", headers=admin)
    ).status_code == 204
    assert agent_id not in await available_ids(client, alice_headers)
    alice = await actor_context(db, alice_id)
    with pytest.raises(PermissionDeniedError):
        await AgentService(db).load_usable_agent(agent_id, alice)


async def test_unpublish_removes_agent_from_available(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    agent = await reusable_agent(client, admin)
    agent_id = agent["id"]
    await publish_agent(client, admin, agent_id)

    _, user_headers, user_id = await create_user(client, admin, role="user")
    assert agent_id in await available_ids(client, user_headers)
    actor = await actor_context(db, user_id)
    await AgentService(db).load_usable_agent(agent_id, actor)

    unpublished = await client.post(f"{AGENTS}/{agent_id}/unpublish", headers=admin)
    assert unpublished.status_code == 200, unpublished.text
    assert unpublished.json()["status"] == "draft"
    assert unpublished.json()["published_at"] is None

    assert agent_id not in await available_ids(client, user_headers)
    assert agent_id not in await available_ids(client, admin)
    actor = await actor_context(db, user_id)
    with pytest.raises(NotFoundError):
        await AgentService(db).load_usable_agent(agent_id, actor)
    with pytest.raises(ConflictError):
        await AgentService(db).load_published(agent_id)

    republished = await publish_agent(client, admin, agent_id)
    assert republished["status"] == "published"
    assert republished["current_version"] == 2
    assert agent_id in await available_ids(client, user_headers)


async def test_available_endpoint_filters_drafts_and_ungranted_selected(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    config_id = await create_model_config(client, admin)
    prompt_id = (await create_prompt(client, admin))["prompt"]["id"]
    _, user_headers, user_id = await create_user(client, admin, role="user")

    draft = await create_publishable_agent(
        client, admin, config_id=config_id, prompt_id=prompt_id, display_name="Draft Agent"
    )
    public = await create_publishable_agent(
        client, admin, config_id=config_id, prompt_id=prompt_id, display_name="Public Agent"
    )
    await publish_agent(client, admin, public["id"])

    selected = await create_publishable_agent(
        client, admin, config_id=config_id, prompt_id=prompt_id, display_name="Selected Agent"
    )
    await publish_agent(client, admin, selected["id"], visibility="selected", max_concurrency=3)

    granted = await create_publishable_agent(
        client, admin, config_id=config_id, prompt_id=prompt_id, display_name="Granted Agent"
    )
    await publish_agent(client, admin, granted["id"], visibility="selected", max_queue_size=7)
    assert (
        await client.put(f"{AGENTS}/{granted['id']}/access/{user_id}", headers=admin)
    ).status_code == 200

    response = await client.get(AVAILABLE, headers=user_headers)
    assert response.status_code == 200, response.text
    items = response.json()
    # Agents from earlier tests share the database; only assert on ours.
    item_ids = {item["id"] for item in items}
    assert {public["id"], granted["id"]} <= item_ids
    assert draft["id"] not in item_ids
    assert selected["id"] not in item_ids
    assert {item["status"] for item in items} == {"published"}

    item = next(entry for entry in items if entry["id"] == granted["id"])
    assert set(item) == {
        "id",
        "display_name",
        "name",
        "description",
        "avatar",
        "status",
        "max_concurrency",
        "max_queue_size",
        "published_at",
        "current_version",
    }
    assert item["display_name"] == "Granted Agent"
    assert item["status"] == "published"
    assert item["max_queue_size"] == 7
    assert item["current_version"] == 1
    assert item["published_at"] is not None
    assert draft["id"] not in {entry["id"] for entry in items}
    assert selected["id"] not in {entry["id"] for entry in items}


async def test_access_management_requires_owner_or_admin(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    config_id = await create_model_config(client, admin)
    prompt_id = (await create_prompt(client, admin))["prompt"]["id"]
    # Publishing and access management are administrator capabilities; the
    # plain user role holds neither agents:publish nor agents:write.
    _, owner_headers, owner_id = await create_user(client, admin, role="admin")
    _, other_headers, other_id = await create_user(client, admin, role="admin")
    _, member_headers, member_id = await create_user(client, admin)

    agent = await create_publishable_agent(
        client, owner_headers, config_id=config_id, prompt_id=prompt_id
    )
    agent_id = agent["id"]
    assert (
        await client.post(
            f"{AGENTS}/{agent_id}/publish",
            headers=owner_headers,
            json={"visibility": "selected"},
        )
    ).status_code == 200

    assert (await client.get(f"{AGENTS}/{agent_id}/access", headers=owner_headers)).status_code == 200
    assert (await client.get(f"{AGENTS}/{agent_id}/access", headers=other_headers)).status_code == 403
    other_grant = await client.put(f"{AGENTS}/{agent_id}/access/{other_id}", headers=other_headers)
    assert other_grant.status_code == 403
    other_revoke = await client.delete(
        f"{AGENTS}/{agent_id}/access/{other_id}", headers=other_headers
    )
    assert other_revoke.status_code == 403
    member_grant = await client.put(
        f"{AGENTS}/{agent_id}/access/{member_id}", headers=member_headers
    )
    assert member_grant.status_code == 403
    member_publish = await client.post(f"{AGENTS}/{agent_id}/publish", headers=member_headers)
    assert member_publish.status_code == 403

    # A different administrator is not the owner and has no implicit ACL.
    admin_grant = await client.put(f"{AGENTS}/{agent_id}/access/{other_id}", headers=admin)
    assert admin_grant.status_code == 403, admin_grant.text
    owner_grant = await client.put(f"{AGENTS}/{agent_id}/access/{other_id}", headers=owner_headers)
    assert owner_grant.status_code == 200, owner_grant.text
    owner_self_grant = await client.put(
        f"{AGENTS}/{agent_id}/access/{owner_id}", headers=owner_headers
    )
    assert owner_self_grant.status_code == 200, owner_self_grant.text
    access = await client.get(f"{AGENTS}/{agent_id}/access", headers=owner_headers)
    assert {item["user_id"] for item in access.json()} == {other_id, owner_id}

    unknown_user = await client.put(
        f"{AGENTS}/{agent_id}/access/not-a-user", headers=owner_headers
    )
    assert unknown_user.status_code == 404


async def test_available_requires_authentication(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    # Both supported roles hold executions:read, so gating is at authentication
    # plus the fixed role catalogue rather than a selectable custom role.
    assert (await client.get(AVAILABLE)).status_code == 401
    _, member_headers, _ = await create_user(client, admin)
    assert (await client.get(AVAILABLE, headers=member_headers)).status_code == 200
    assert (await client.get(AVAILABLE, headers=admin)).status_code == 200
