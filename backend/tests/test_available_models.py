from __future__ import annotations

from httpx import AsyncClient


async def _create_model(
    client: AsyncClient,
    admin: dict[str, str],
    *,
    name: str,
    provider_id: str,
    enabled: bool = True,
    supports_tools: bool = True,
    roles: list[str] | None = None,
) -> dict:
    payload = {
        "name": name,
        "display_name": name,
        "provider_id": provider_id,
        "model_name": name,
        "enabled": enabled,
        "capabilities": {"supports_tools": supports_tools},
    }
    if roles is not None:
        payload["roles"] = roles
    response = await client.post(
        "/api/v1/model-configs",
        headers=admin,
        json=payload,
    )
    assert response.status_code == 201, response.text
    return response.json()


async def test_available_models_filters_unusable_configs(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    provider = await client.post(
        "/api/v1/model-providers",
        headers=admin,
        json={"name": "available-provider", "provider_type": "mock"},
    )
    assert provider.status_code == 201, provider.text
    provider_id = provider.json()["id"]

    usable = await _create_model(client, admin, name="usable-model", provider_id=provider_id)
    await _create_model(
        client, admin, name="disabled-model", provider_id=provider_id, enabled=False
    )
    await _create_model(
        client,
        admin,
        name="no-tools-model",
        provider_id=provider_id,
        supports_tools=False,
    )
    await _create_model(
        client,
        admin,
        name="embedding-only-model",
        provider_id=provider_id,
        roles=["embedding"],
    )

    response = await client.get("/api/v1/model-configs/available", headers=admin)
    assert response.status_code == 200, response.text
    items = response.json()
    ids = {item["id"] for item in items}
    assert usable["id"] in ids
    usable_item = next(item for item in items if item["id"] == usable["id"])
    assert usable_item["provider_name"] == "available-provider"
    assert "disabled-model" not in {item["name"] for item in items}
    assert "no-tools-model" not in {item["name"] for item in items}
    assert "embedding-only-model" not in {item["name"] for item in items}
    assert all("api_key" not in item for item in items)


async def test_available_models_hides_disabled_provider(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    provider = await client.post(
        "/api/v1/model-providers",
        headers=admin,
        json={"name": "hidden-provider", "provider_type": "mock", "enabled": False},
    )
    assert provider.status_code == 201, provider.text
    await _create_model(
        client, admin, name="hidden-model", provider_id=provider.json()["id"]
    )

    response = await client.get("/api/v1/model-configs/available", headers=admin)
    assert response.status_code == 200, response.text
    assert all(item["name"] != "hidden-model" for item in response.json())
