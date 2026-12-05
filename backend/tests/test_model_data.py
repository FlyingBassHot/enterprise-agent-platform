from __future__ import annotations

import uuid

from httpx import AsyncClient

API = "/api/v1"


def _name(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


async def test_provider_and_config_references_are_enforced(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    provider = await client.post(
        f"{API}/model-providers",
        headers=admin,
        json={"name": _name("data-provider"), "provider_type": "mock"},
    )
    assert provider.status_code == 201, provider.text
    provider_body = provider.json()

    duplicate = await client.post(
        f"{API}/model-providers",
        headers=admin,
        json={"name": provider_body["name"], "provider_type": "mock"},
    )
    assert duplicate.status_code == 409, duplicate.text

    config = await client.post(
        f"{API}/model-configs",
        headers=admin,
        json={
            "name": _name("data-config"),
            "provider_id": provider_body["id"],
            "model_name": "mock-agent",
            "is_default": True,
        },
    )
    assert config.status_code == 201, config.text
    config_body = config.json()
    assert config_body["is_default"] is True

    blocked = await client.delete(
        f"{API}/model-providers/{provider_body['id']}", headers=admin
    )
    assert blocked.status_code == 409, blocked.text

    deleted_config = await client.delete(
        f"{API}/model-configs/{config_body['id']}", headers=admin
    )
    assert deleted_config.status_code == 204, deleted_config.text
    deleted_provider = await client.delete(
        f"{API}/model-providers/{provider_body['id']}", headers=admin
    )
    assert deleted_provider.status_code == 204, deleted_provider.text
    assert (
        await client.get(f"{API}/model-configs/{config_body['id']}", headers=admin)
    ).status_code == 404


async def test_default_config_is_exclusive_and_updates_persist(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    provider = await client.post(
        f"{API}/model-providers",
        headers=admin,
        json={"name": _name("default-provider"), "provider_type": "mock"},
    )
    assert provider.status_code == 201, provider.text
    provider_id = provider.json()["id"]

    first = await client.post(
        f"{API}/model-configs",
        headers=admin,
        json={
            "name": _name("default-first"),
            "provider_id": provider_id,
            "model_name": "mock-agent",
            "is_default": True,
        },
    )
    assert first.status_code == 201, first.text
    second = await client.post(
        f"{API}/model-configs",
        headers=admin,
        json={
            "name": _name("default-second"),
            "provider_id": provider_id,
            "model_name": "mock-agent",
            "is_default": True,
        },
    )
    assert second.status_code == 201, second.text

    configs = await client.get(f"{API}/model-configs", headers=admin)
    assert configs.status_code == 200
    by_id = {item["id"]: item for item in configs.json()}
    assert by_id[first.json()["id"]]["is_default"] is False
    assert by_id[second.json()["id"]]["is_default"] is True
    assert sum(1 for item in by_id.values() if item["is_default"]) == 1

    updated = await client.patch(
        f"{API}/model-configs/{second.json()['id']}",
        headers=admin,
        json={
            "display_name": "Updated Default",
            "params": {"temperature": 0.7, "max_tokens": 1024, "top_p": 0.9},
            "enabled": False,
            "description": "changed",
        },
    )
    assert updated.status_code == 200, updated.text
    body = updated.json()
    assert body["display_name"] == "Updated Default"
    assert body["params"]["temperature"] == 0.7
    assert body["enabled"] is False
    assert body["description"] == "changed"

    health = await client.post(
        f"{API}/model-configs/{second.json()['id']}/health", headers=admin
    )
    assert health.status_code == 200
    assert health.json()["ok"] is False


async def test_api_key_is_encrypted_masked_and_scoped_to_host(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    secret = "sk-data-secret-value"
    provider = await client.post(
        f"{API}/model-providers",
        headers=admin,
        json={
            "name": _name("key-provider"),
            "provider_type": "openai_compatible",
            "base_url": "https://llm.example.test/v1",
            "api_key": secret,
        },
    )
    assert provider.status_code == 201, provider.text
    body = provider.json()
    assert body["has_api_key"] is True
    assert secret not in str(body)
    assert body["masked_api_key"]

    keep = await client.patch(
        f"{API}/model-providers/{body['id']}", headers=admin, json={"description": "same host"}
    )
    assert keep.status_code == 200
    assert keep.json()["has_api_key"] is True

    cleared = await client.patch(
        f"{API}/model-providers/{body['id']}",
        headers=admin,
        json={"base_url": "https://other.example.test/v1"},
    )
    assert cleared.status_code == 200
    assert cleared.json()["has_api_key"] is False

    replaced = await client.patch(
        f"{API}/model-providers/{body['id']}",
        headers=admin,
        json={"api_key": "sk-new-secret"},
    )
    assert replaced.status_code == 200
    assert replaced.json()["has_api_key"] is True
    assert "sk-new-secret" not in str(replaced.json())
