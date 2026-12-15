from __future__ import annotations

from httpx import AsyncClient

from app.core.contracts import ChatMessage, ModelConfigResolver
from app.infrastructure.model_gateway.openai_compatible import OpenAICompatibleProvider


async def test_mock_provider_and_config_lifecycle(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    provider = await client.post(
        "/api/v1/model-providers",
        headers=admin,
        json={
            "name": "mock-local",
            "provider_type": "mock",
            "description": "offline demo provider",
        },
    )
    assert provider.status_code == 201, provider.text
    provider_body = provider.json()
    assert provider_body["provider_type"] == "mock"

    config = await client.post(
        "/api/v1/model-configs",
        headers=admin,
        json={
            "name": "mock-fast",
            "display_name": "Mock Fast",
            "provider_id": provider_body["id"],
            "model_name": "mock-agent",
            "is_default": True,
            "capabilities": {"supports_tools": True},
        },
    )
    assert config.status_code == 201, config.text
    config_body = config.json()
    assert config_body["provider_name"] == "mock-local"
    assert config_body["is_default"] is True

    health = await client.post(
        f"/api/v1/model-configs/{config_body['id']}/health", headers=admin
    )
    assert health.status_code == 200
    assert health.json()["ok"] is True

    configs = await client.get("/api/v1/model-configs", headers=admin)
    assert configs.status_code == 200
    assert any(item["id"] == config_body["id"] for item in configs.json())


async def test_provider_url_change_clears_stored_key(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    provider = await client.post(
        "/api/v1/model-providers",
        headers=admin,
        json={
            "name": "secret-provider",
            "provider_type": "openai_compatible",
            "base_url": "https://llm.example.test/v1",
            "api_key": "sk-test-secret-value",
        },
    )
    assert provider.status_code == 201, provider.text
    provider_body = provider.json()
    assert provider_body["has_api_key"] is True

    updated = await client.patch(
        f"/api/v1/model-providers/{provider_body['id']}",
        headers=admin,
        json={"base_url": "https://attacker.example/v1"},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["has_api_key"] is False


async def test_user_cannot_access_model_providers(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    await client.post(
        "/api/v1/users",
        headers=admin,
        json={
            "username": "model-user",
            "password": "user-pass-123",
            "role_names": ["user"],
        },
    )
    login = await client.post(
        "/api/v1/auth/login",
        json={"username": "model-user", "password": "user-pass-123"},
    )
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    providers = await client.get("/api/v1/model-providers", headers=headers)
    assert providers.status_code == 403, providers.text
    forbidden = await client.post(
        "/api/v1/model-providers",
        headers=headers,
        json={
            "name": "user-provider",
            "provider_type": "mock",
        },
    )
    assert forbidden.status_code == 403


async def test_model_capabilities_round_trip_and_budget_validation(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    provider = await client.post(
        "/api/v1/model-providers",
        headers=admin,
        json={"name": "capability-provider", "provider_type": "mock"},
    )
    assert provider.status_code == 201, provider.text
    provider_id = provider.json()["id"]

    config = await client.post(
        "/api/v1/model-configs",
        headers=admin,
        json={
            "name": "capability-model",
            "provider_id": provider_id,
            "model_name": "mock-agent",
            "params": {"temperature": 0.2, "max_tokens": 4096, "top_p": 1},
            "capabilities": {
                "context_window": 65536,
                "max_output_tokens": 4096,
                "reserve_tokens": 8192,
                "supports_reasoning": True,
                "reasoning_efforts": ["low", "high"],
                "reasoning_field": "reasoning_content",
                "thinking_format": "reasoning_content",
            },
        },
    )
    assert config.status_code == 201, config.text
    capabilities = config.json()["capabilities"]
    assert capabilities["context_window"] == 65536
    assert capabilities["reserve_tokens"] == 8192
    assert capabilities["supports_reasoning"] is True
    assert capabilities["reasoning_efforts"] == ["low", "high"]

    invalid = await client.post(
        "/api/v1/model-configs",
        headers=admin,
        json={
            "name": "invalid-budget-model",
            "provider_id": provider_id,
            "model_name": "mock-agent",
            "params": {"max_tokens": 4096},
            "capabilities": {"context_window": 4096},
        },
    )
    assert invalid.status_code == 422, invalid.text

    invalid_reserve = await client.post(
        "/api/v1/model-configs",
        headers=admin,
        json={
            "name": "invalid-reserve-model",
            "provider_id": provider_id,
            "model_name": "mock-agent",
            "params": {"max_tokens": 8192},
            "capabilities": {"context_window": 32768, "reserve_tokens": 30000},
        },
    )
    assert invalid_reserve.status_code == 422, invalid_reserve.text


async def test_auto_output_limit_uses_context_fallback(
    client: AsyncClient, admin: dict[str, str], db
) -> None:
    from app.modules.model.service import ModelService

    provider = await client.post(
        "/api/v1/model-providers",
        headers=admin,
        json={"name": "auto-output-provider", "provider_type": "mock"},
    )
    assert provider.status_code == 201, provider.text
    provider_id = provider.json()["id"]

    config = await client.post(
        "/api/v1/model-configs",
        headers=admin,
        json={
            "name": "auto-output-model",
            "provider_id": provider_id,
            "model_name": "mock-agent",
            "params": {"max_tokens": 16384},
            "capabilities": {"context_window": 65536},
        },
    )
    assert config.status_code == 201, config.text
    resolved = await ModelService(db).resolve(config.json()["id"])
    assert resolved.max_tokens == 32000

    capped = await client.post(
        "/api/v1/model-configs",
        headers=admin,
        json={
            "name": "capped-output-model",
            "provider_id": provider_id,
            "model_name": "mock-agent",
            "params": {"max_tokens": 16384},
            "capabilities": {
                "context_window": 65536,
                "max_output_tokens": 4096,
            },
        },
    )
    assert capped.status_code == 201, capped.text
    resolved_capped = await ModelService(db).resolve(capped.json()["id"])
    assert resolved_capped.max_tokens == 4096

    fixed = await client.post(
        "/api/v1/model-configs",
        headers=admin,
        json={
            "name": "fixed-output-model",
            "provider_id": provider_id,
            "model_name": "mock-agent",
            "params": {"max_tokens": 16384},
            "capabilities": {
                "context_window": 65536,
                "auto_output_limit": False,
            },
        },
    )
    assert fixed.status_code == 201, fixed.text
    resolved_fixed = await ModelService(db).resolve(fixed.json()["id"])
    assert resolved_fixed.max_tokens == 16384


def test_openai_payload_merges_system_messages_to_leading() -> None:
    provider = OpenAICompatibleProvider(
        ModelConfigResolver(
            provider_type="local",
            model="qwen/qwen3.8-27b",
            base_url="http://127.0.0.1:1234/v1",
        )
    )
    payload = provider._payload(
        [
            ChatMessage(role="system", content="base system"),
            ChatMessage(role="user", content="hi"),
            ChatMessage(role="assistant", content="hello"),
            ChatMessage(role="system", content="platform context"),
            ChatMessage(role="user", content="next"),
        ],
        (),
        None,
        None,
        True,
    )

    messages = payload["messages"]
    assert [message["role"] for message in messages] == ["system", "user", "assistant", "user"]
    assert messages[0]["content"] == "base system\n\nplatform context"
    assert messages[1]["content"] == "hi"


async def test_local_provider_probe_discovers_models(
    client: AsyncClient, admin: dict[str, str], monkeypatch
) -> None:
    from app.infrastructure.model_gateway.openai_compatible import (
        OpenAICompatibleProvider,
    )

    async def fake_probe(self, timeout: float = 3.0) -> dict:
        return {
            "ok": True,
            "message": "fake vLLM",
            "latency_ms": 3,
            "models": [
                {"id": "Qwen/Qwen3-8B", "owned_by": "vllm"},
                {"id": "Qwen2.5-72B-Instruct", "owned_by": "vllm"},
            ],
        }

    monkeypatch.setattr(OpenAICompatibleProvider, "probe_metadata", fake_probe)

    missing = await client.post(
        "/api/v1/model-providers",
        headers=admin,
        json={"name": "local-without-url", "provider_type": "local"},
    )
    assert missing.status_code == 422, missing.text

    provider = await client.post(
        "/api/v1/model-providers",
        headers=admin,
        json={
            "name": "local-vllm",
            "provider_type": "local",
            "base_url": "http://10.0.0.5:8080/v1/",
        },
    )
    assert provider.status_code == 201, provider.text
    body = provider.json()
    assert body["provider_type"] == "local"
    assert body["base_url"] == "http://10.0.0.5:8080/v1"

    probe = await client.post(
        "/api/v1/model-providers/probe",
        headers=admin,
        json={"provider_id": body["id"]},
    )
    assert probe.status_code == 200, probe.text
    probed = probe.json()
    assert probed["ok"] is True
    assert [item["id"] for item in probed["models"]] == [
        "Qwen/Qwen3-8B",
        "Qwen2.5-72B-Instruct",
    ]

    unsaved = await client.post(
        "/api/v1/model-providers/probe",
        headers=admin,
        json={"provider_type": "local", "base_url": "http://10.0.0.6:9000/v1"},
    )
    assert unsaved.status_code == 200, unsaved.text
    assert unsaved.json()["ok"] is True
