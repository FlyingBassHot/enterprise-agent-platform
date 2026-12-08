from __future__ import annotations

import uuid

from httpx import AsyncClient

from app.infrastructure.model_gateway.openai_compatible import parse_models_metadata
from app.modules.model.catalog import find_catalog_entry

API = "/api/v1"


def _name(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


def test_catalog_matches_known_families_conservatively() -> None:
    qwen35 = find_catalog_entry("Qwen/Qwen3.5-397B-A17B")
    assert qwen35 is not None
    assert qwen35.id == "qwen3.5"
    assert qwen35.context_window == 262144
    assert qwen35.supports_vision is True
    assert qwen35.thinking_format == "reasoning_content"

    qwen3 = find_catalog_entry("Qwen/Qwen3-8B-AWQ")
    assert qwen3 is not None
    assert qwen3.id == "qwen3"
    assert qwen3.context_window == 32768
    assert qwen3.supports_vision is False

    qwen25 = find_catalog_entry("Qwen2.5-72B-Instruct")
    assert qwen25 is not None
    assert qwen25.id == "qwen2.5"
    assert qwen25.context_window == 131072

    qwen25_vl = find_catalog_entry("Qwen/Qwen2.5-VL-7B-Instruct")
    assert qwen25_vl is not None
    assert qwen25_vl.id == "qwen2.5-vl"
    assert qwen25_vl.supports_vision is True

    deepseek_v4 = find_catalog_entry("deepseek-v4.1-flash")
    assert deepseek_v4 is not None
    assert deepseek_v4.id == "deepseek-v4"
    assert deepseek_v4.context_window == 1_000_000

    r1 = find_catalog_entry("deepseek-ai/DeepSeek-R1-Distill-Qwen-32B")
    assert r1 is not None
    assert r1.id == "deepseek-r1"
    assert r1.supports_tools is False

    assert find_catalog_entry("gpt-4o-mini") is None
    assert find_catalog_entry("") is None


def test_parse_vllm_models_metadata() -> None:
    assert parse_models_metadata(
        {"data": [{"id": "Qwen/Qwen3-8B", "max_model_len": 40960}]},
        "Qwen/Qwen3-8B",
    ) == {"context_window": 40960}

    assert parse_models_metadata(
        {"data": [{"id": "local-model", "context_length": 131072}]},
        "local-model",
    ) == {"context_window": 131072}

    assert parse_models_metadata(
        {
            "data": [
                {"id": "other", "max_model_len": 8192},
                {"id": "wanted", "model_info": {"max_model_len": 65536}},
            ]
        },
        "wanted",
    ) == {"context_window": 65536}

    # A single-entry local server is unambiguous even when its id differs from
    # the configured alias.
    assert parse_models_metadata(
        {"data": [{"id": "served-name", "max_model_len": 32768}]},
        "my-alias",
    ) == {"context_window": 32768}

    assert parse_models_metadata({"data": []}, "anything") == {}
    assert parse_models_metadata({"data": "bad"}, "anything") == {}
    assert parse_models_metadata(
        {"data": [{"id": "a", "max_model_len": 0}]}, "a"
    ) == {}


async def test_create_fills_catalog_values_and_keeps_overrides(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    provider = await client.post(
        f"{API}/model-providers",
        headers=admin,
        json={"name": _name("catalog-provider"), "provider_type": "mock"},
    )
    assert provider.status_code == 201, provider.text
    provider_id = provider.json()["id"]

    auto = await client.post(
        f"{API}/model-configs",
        headers=admin,
        json={
            "name": _name("catalog-qwen"),
            "provider_id": provider_id,
            "model_name": "Qwen/Qwen3.5-397B-A17B",
        },
    )
    assert auto.status_code == 201, auto.text
    body = auto.json()
    assert body["capabilities"]["context_window"] == 262144
    assert body["capabilities"]["reserve_tokens"] == 16384
    assert body["capabilities"]["supports_vision"] is True
    assert body["capabilities"]["supports_reasoning"] is True
    assert body["capabilities"]["thinking_format"] == "reasoning_content"
    assert body["params"]["max_tokens"] == 8192
    assert body["catalog"]["id"] == "qwen3.5"
    assert body["catalog"]["source"] == "catalog"

    override = await client.post(
        f"{API}/model-configs",
        headers=admin,
        json={
            "name": _name("catalog-override"),
            "provider_id": provider_id,
            "model_name": "Qwen/Qwen3-8B",
            "params": {"temperature": 0.2, "max_tokens": 2048, "top_p": 1},
            "capabilities": {
                "context_window": 65536,
                "supports_vision": True,
                "supports_reasoning": False,
            },
        },
    )
    assert override.status_code == 201, override.text
    overridden = override.json()
    assert overridden["capabilities"]["context_window"] == 65536
    assert overridden["capabilities"]["supports_vision"] is True
    assert overridden["capabilities"]["supports_reasoning"] is False
    assert overridden["params"]["max_tokens"] == 2048
    # Catalog still fills fields the request did not mention.
    assert overridden["capabilities"]["reserve_tokens"] == 4096
    assert overridden["capabilities"]["thinking_format"] == "reasoning_content"


async def test_catalog_lookup_and_update_on_model_change(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    catalog = await client.get(f"{API}/model-catalog", headers=admin)
    assert catalog.status_code == 200, catalog.text
    assert {entry["id"] for entry in catalog.json()} >= {"qwen3.5", "deepseek-r1"}

    lookup = await client.get(
        f"{API}/model-catalog/lookup",
        headers=admin,
        params={"model_name": "deepseek-ai/DeepSeek-R1"},
    )
    assert lookup.status_code == 200, lookup.text
    assert lookup.json()["entry"]["id"] == "deepseek-r1"

    missing = await client.get(
        f"{API}/model-catalog/lookup",
        headers=admin,
        params={"model_name": "unknown-model"},
    )
    assert missing.status_code == 200
    assert missing.json()["entry"] is None

    provider = await client.post(
        f"{API}/model-providers",
        headers=admin,
        json={"name": _name("update-provider"), "provider_type": "mock"},
    )
    provider_id = provider.json()["id"]
    created = await client.post(
        f"{API}/model-configs",
        headers=admin,
        json={
            "name": _name("update-catalog"),
            "provider_id": provider_id,
            "model_name": "custom-model",
            "params": {"temperature": 0.2, "max_tokens": 2048, "top_p": 1},
        },
    )
    assert created.status_code == 201, created.text
    config_id = created.json()["id"]
    assert created.json()["capabilities"]["context_window"] == 32768

    updated = await client.patch(
        f"{API}/model-configs/{config_id}",
        headers=admin,
        json={"model_name": "Qwen2.5-72B-Instruct"},
    )
    assert updated.status_code == 200, updated.text
    body = updated.json()
    assert body["capabilities"]["context_window"] == 131072
    assert body["catalog"]["id"] == "qwen2.5"
    assert body["params"]["max_tokens"] == 2048


async def test_vllm_probe_fills_context_and_failure_falls_back(
    client: AsyncClient, admin: dict[str, str], monkeypatch
) -> None:
    from app.infrastructure.model_gateway.openai_compatible import (
        OpenAICompatibleProvider,
    )

    async def fake_probe(self, timeout: float = 3.0) -> dict:
        return {
            "ok": True,
            "message": "fake vLLM",
            "context_window": 40960,
            "latency_ms": 1,
        }

    monkeypatch.setattr(OpenAICompatibleProvider, "probe_metadata", fake_probe)
    provider = await client.post(
        f"{API}/model-providers",
        headers=admin,
        json={
            "name": _name("probe-provider"),
            "provider_type": "openai_compatible",
            "base_url": "http://127.0.0.1:9/v1",
        },
    )
    assert provider.status_code == 201, provider.text
    provider_id = provider.json()["id"]

    probed = await client.post(
        f"{API}/model-configs",
        headers=admin,
        json={
            "name": _name("probe-custom"),
            "provider_id": provider_id,
            "model_name": "custom-local",
        },
    )
    assert probed.status_code == 201, probed.text
    assert probed.json()["capabilities"]["context_window"] == 40960
    assert probed.json()["catalog"] is None

    explicit = await client.post(
        f"{API}/model-configs",
        headers=admin,
        json={
            "name": _name("probe-override"),
            "provider_id": provider_id,
            "model_name": "Qwen/Qwen3-8B",
            "params": {"temperature": 0.2, "max_tokens": 2048, "top_p": 1},
            "capabilities": {"context_window": 65536},
        },
    )
    assert explicit.status_code == 201, explicit.text
    assert explicit.json()["capabilities"]["context_window"] == 65536

    async def broken_probe(self, timeout: float = 3.0) -> dict:
        raise RuntimeError("probe unavailable")

    monkeypatch.setattr(OpenAICompatibleProvider, "probe_metadata", broken_probe)
    fallback = await client.post(
        f"{API}/model-configs",
        headers=admin,
        json={
            "name": _name("probe-fallback"),
            "provider_id": provider_id,
            "model_name": "Qwen2.5-72B-Instruct",
        },
    )
    assert fallback.status_code == 201, fallback.text
    assert fallback.json()["capabilities"]["context_window"] == 131072


def test_catalog_covers_qwen36_flash_and_deepseek_vision() -> None:
    qwen36 = find_catalog_entry("qwen3.6-flash")
    assert qwen36 is not None
    assert qwen36.id == "qwen3.6"
    assert qwen36.context_window == 65536
    assert qwen36.supports_vision is True
    assert qwen36.supports_reasoning is True

    deepseek_v4 = find_catalog_entry("deepseek-v4.1-flash")
    assert deepseek_v4 is not None
    assert deepseek_v4.supports_vision is True
