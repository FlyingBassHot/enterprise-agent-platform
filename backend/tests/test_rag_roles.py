"""RAG model roles: resolution, inheritance, validation, probes and secrecy."""

from __future__ import annotations

import json
import time

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import decrypt_secret
from app.infrastructure.database.session import get_session_factory
from app.modules.model.models import ModelProvider
from app.modules.model.rag_roles import (
    ROLE_CHAT,
    ROLE_EMBEDDING,
    ROLE_MEMORY,
    ROLE_RERANKER,
    ROLE_VISION,
    RagModelRole,
    RagRoleService,
    RagRoleUnavailable,
    embedding_role,
    resolve_rag_role,
)
from tests.test_agents import create_user

API = "/api/v1"
ROLES_API = f"{API}/model-roles"


def unique(prefix: str) -> str:
    return f"{prefix}-{time.time_ns()}"


@pytest.fixture(autouse=True)
async def _clean_roles(client: AsyncClient):
    async with get_session_factory()() as db:
        await db.execute(delete(RagModelRole))
        await db.commit()
    yield
    async with get_session_factory()() as db:
        await db.execute(delete(RagModelRole))
        await db.commit()


async def _provider(
    client: AsyncClient,
    admin: dict[str, str],
    *,
    provider_type: str = "mock",
    base_url: str | None = None,
    api_key: str | None = None,
) -> str:
    response = await client.post(
        f"{API}/model-providers",
        headers=admin,
        json={
            "name": unique("role-provider"),
            "provider_type": provider_type,
            "base_url": base_url,
            "api_key": api_key,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def _config(
    client: AsyncClient,
    admin: dict[str, str],
    provider_id: str,
    *,
    model_name: str = "mock-agent",
    capabilities: dict | None = None,
    extra: dict | None = None,
    roles: list[str] | None = None,
    is_default: bool = False,
) -> str:
    response = await client.post(
        f"{API}/model-configs",
        headers=admin,
        json={
            "name": unique("role-config"),
            "provider_id": provider_id,
            "model_name": model_name,
            "capabilities": capabilities or {},
            "extra": extra or {},
            "roles": roles or ["chat"],
            "is_default": is_default,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def test_chat_default_fallback_and_memory_inheritance(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    provider_id = await _provider(client, admin)
    chat_config = await _config(client, admin, provider_id, is_default=True)

    roles = (await client.get(ROLES_API, headers=admin)).json()
    by_role = {row["role"]: row for row in roles}
    assert by_role[ROLE_CHAT]["available"] is True
    assert by_role[ROLE_CHAT]["config_id"] == chat_config
    assert by_role[ROLE_CHAT]["inherited_from"] == "default"
    assert by_role[ROLE_MEMORY]["available"] is True
    assert by_role[ROLE_MEMORY]["config_id"] == chat_config
    assert by_role[ROLE_MEMORY]["inherited_from"] == ROLE_CHAT
    assert by_role[ROLE_EMBEDDING]["available"] is False
    assert by_role[ROLE_RERANKER]["optional"] is True

    bound = await client.put(
        f"{ROLES_API}/{ROLE_CHAT}",
        headers=admin,
        json={"config_id": chat_config},
    )
    assert bound.status_code == 200, bound.text
    assert bound.json()["direct_config_id"] == chat_config
    assert bound.json()["inherited_from"] is None


async def test_vision_requires_vision_capability(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    provider_id = await _provider(client, admin)
    plain = await _config(client, admin, provider_id)
    rejected = await client.put(
        f"{ROLES_API}/{ROLE_VISION}", headers=admin, json={"config_id": plain}
    )
    assert rejected.status_code == 422, rejected.text

    vision_config = await _config(
        client,
        admin,
        provider_id,
        capabilities={"supports_vision": True},
        roles=["vision"],
    )
    accepted = await client.put(
        f"{ROLES_API}/{ROLE_VISION}", headers=admin, json={"config_id": vision_config}
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["available"] is True
    assert accepted.json()["supports_vision"] is True

    unresolved = await client.put(
        f"{ROLES_API}/{ROLE_VISION}", headers=admin, json={"config_id": None}
    )
    assert unresolved.status_code == 422, unresolved.text


async def test_embedding_dimensions_and_unknown_bindings(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    provider_id = await _provider(client, admin)
    config_id = await _config(
        client,
        admin,
        provider_id,
        extra={"embedding_dimensions": 8},
        roles=["embedding"],
    )
    not_declared = await _config(client, admin, provider_id)
    rejected = await client.put(
        f"{ROLES_API}/{ROLE_EMBEDDING}",
        headers=admin,
        json={"config_id": not_declared},
    )
    assert rejected.status_code == 422, rejected.text

    bound = await client.put(
        f"{ROLES_API}/{ROLE_EMBEDDING}", headers=admin, json={"config_id": config_id}
    )
    assert bound.status_code == 200, bound.text
    assert bound.json()["embedding_dimensions"] == 8

    override = await client.put(
        f"{ROLES_API}/{ROLE_EMBEDDING}",
        headers=admin,
        json={"config_id": config_id, "embedding_dimensions": 4},
    )
    assert override.status_code == 200, override.text
    assert override.json()["embedding_dimensions"] == 4

    missing = await client.put(
        f"{ROLES_API}/{ROLE_EMBEDDING}", headers=admin, json={"config_id": None}
    )
    assert missing.status_code == 422, missing.text

    bad_config = await client.put(
        f"{ROLES_API}/{ROLE_EMBEDDING}",
        headers=admin,
        json={"config_id": "does-not-exist"},
    )
    assert bad_config.status_code == 404, bad_config.text

    unknown_role = await client.put(
        f"{ROLES_API}/not-a-role", headers=admin, json={"config_id": config_id}
    )
    assert unknown_role.status_code == 422, unknown_role.text

    reset = await client.delete(f"{ROLES_API}/{ROLE_EMBEDDING}", headers=admin)
    assert reset.status_code == 204, reset.text
    async with get_session_factory()() as db:
        with pytest.raises(RagRoleUnavailable):
            await embedding_role(db)
        resolved = await resolve_rag_role(db, ROLE_EMBEDDING)
        assert resolved.available is False
        assert resolved.issues


async def test_probes_use_synthetic_input_and_never_leak_keys(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    secret = f"sk-test-{time.time_ns()}"
    provider_id = await _provider(client, admin)
    chat_config = await _config(client, admin, provider_id)
    await client.put(f"{ROLES_API}/{ROLE_CHAT}", headers=admin, json={"config_id": chat_config})

    chat_probe = await client.post(f"{ROLES_API}/{ROLE_CHAT}/probe", headers=admin)
    assert chat_probe.status_code == 200, chat_probe.text
    assert chat_probe.json()["ok"] is True

    rerank_config = await _config(
        client, admin, provider_id, roles=["reranker"]
    )
    await client.put(
        f"{ROLES_API}/{ROLE_RERANKER}", headers=admin, json={"config_id": rerank_config}
    )
    rerank_probe = await client.post(f"{ROLES_API}/{ROLE_RERANKER}/probe", headers=admin)
    assert rerank_probe.json()["ok"] is True

    embedding_provider = await _provider(
        client,
        admin,
        provider_type="openai_compatible",
        base_url="http://fake.local",
        api_key=secret,
    )
    embedding_config = await _config(
        client,
        admin,
        embedding_provider,
        model_name="text-embedding-test",
        extra={"embedding_dimensions": 4},
        roles=["embedding"],
    )
    await client.put(
        f"{ROLES_API}/{ROLE_EMBEDDING}",
        headers=admin,
        json={"config_id": embedding_config, "embedding_dimensions": 4},
    )

    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["authorization"] = request.headers.get("authorization", "")
        seen["body"] = request.content.decode()
        return httpx.Response(200, json={"data": [{"embedding": [0.1, 0.2, 0.3, 0.4]}]})

    async with get_session_factory()() as db:
        service = RagRoleService(db, http_transport=httpx.MockTransport(handler))
        probe = await service.probe(ROLE_EMBEDDING)
    assert probe["ok"] is True, probe
    assert probe["dimension"] == 4
    assert seen["authorization"] == f"Bearer {secret}"
    assert json.loads(seen["body"])["model"] == "text-embedding-test"
    assert secret not in json.dumps(probe)

    async with get_session_factory()() as db:
        service = RagRoleService(
            db,
            http_transport=httpx.MockTransport(
                lambda request: httpx.Response(
                    200, json={"data": [{"embedding": [0.1, 0.2]}]}
                )
            ),
        )
        mismatch = await service.probe(ROLE_EMBEDDING)
    assert mismatch["ok"] is False
    assert "维度不一致" in mismatch["message"]

    roles_payload = await client.get(ROLES_API, headers=admin)
    assert secret not in roles_payload.text


async def test_rerank_probe_speaks_dashscope_when_configured(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    provider_id = await _provider(
        client,
        admin,
        provider_type="openai_compatible",
        base_url="https://ws-demo.cn-beijing.maas.aliyuncs.com/compatible-mode/v1",
        api_key=f"sk-native-{time.time_ns()}",
    )
    config_id = await _config(
        client,
        admin,
        provider_id,
        model_name="qwen3.7-text-rerank",
        extra={"rerank_style": "dashscope"},
        roles=["reranker"],
    )
    bound = await client.put(
        f"{ROLES_API}/{ROLE_RERANKER}", headers=admin, json={"config_id": config_id}
    )
    assert bound.status_code == 200, bound.text

    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["body"] = request.content.decode()
        return httpx.Response(
            200, json={"output": {"results": [{"index": 1, "relevance_score": 0.4}]}}
        )

    async with get_session_factory()() as db:
        probe = await RagRoleService(
            db, http_transport=httpx.MockTransport(handler)
        ).probe(ROLE_RERANKER)
    assert probe["ok"] is True, probe
    assert seen["url"] == (
        "https://ws-demo.cn-beijing.maas.aliyuncs.com"
        "/api/v1/services/rerank/text-rerank/text-rerank"
    )
    body = json.loads(seen["body"])
    assert body["model"] == "qwen3.7-text-rerank"
    assert body["input"] == {"query": "ping", "documents": ["alpha", "beta"]}
    assert body["parameters"]["top_n"] == 1


async def test_role_admin_permissions(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    provider_id = await _provider(client, admin)
    config_id = await _config(client, admin, provider_id)
    _, member, _ = await create_user(client, admin, role="user")

    readable = await client.get(ROLES_API, headers=member)
    assert readable.status_code == 403, readable.text

    forbidden = await client.put(
        f"{ROLES_API}/{ROLE_CHAT}", headers=member, json={"config_id": config_id}
    )
    assert forbidden.status_code == 403, forbidden.text

    forbidden_probe = await client.post(
        f"{ROLES_API}/{ROLE_CHAT}/probe", headers=member
    )
    assert forbidden_probe.status_code == 403, forbidden_probe.text

    anonymous = await client.get(ROLES_API)
    assert anonymous.status_code == 401, anonymous.text

    reset = await client.delete(f"{ROLES_API}/{ROLE_CHAT}", headers=admin)
    assert reset.status_code == 204, reset.text


async def test_provider_secret_is_stored_encrypted(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    secret = f"sk-encrypted-{time.time_ns()}"
    provider_id = await _provider(
        client,
        admin,
        provider_type="openai_compatible",
        base_url="http://fake.local",
        api_key=secret,
    )
    provider = await db.get(ModelProvider, provider_id)
    assert provider is not None
    assert provider.api_key_encrypted
    assert secret not in provider.api_key_encrypted
    assert decrypt_secret(provider.api_key_encrypted) == secret

    listing = await client.get(f"{API}/model-providers", headers=admin)
    assert secret not in listing.text
    masked = next(row for row in listing.json() if row["id"] == provider_id)
    assert masked["masked_api_key"] == "********"


async def test_embedding_role_validates_batch_against_provider_limit(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    provider_id = await _provider(
        client,
        admin,
        provider_type="openai_compatible",
        base_url="https://ws-demo.cn-beijing.maas.aliyuncs.com/compatible-mode/v1",
        api_key=f"sk-batch-{time.time_ns()}",
    )
    config_id = await _config(
        client,
        admin,
        provider_id,
        model_name="qwen3.7-text-embedding-flash",
        extra={"embedding_dimensions": 1024},
        roles=["embedding"],
    )

    rejected = await client.put(
        f"{ROLES_API}/{ROLE_EMBEDDING}",
        headers=admin,
        json={"config_id": config_id, "embedding_dimensions": 1024, "batch_size": 25},
    )
    assert rejected.status_code == 422, rejected.text
    assert "20" in rejected.text

    accepted = await client.put(
        f"{ROLES_API}/{ROLE_EMBEDDING}",
        headers=admin,
        json={"config_id": config_id, "embedding_dimensions": 1024, "batch_size": 20},
    )
    assert accepted.status_code == 200, accepted.text

    defaulted = await client.put(
        f"{ROLES_API}/{ROLE_EMBEDDING}",
        headers=admin,
        json={"config_id": config_id, "embedding_dimensions": 1024},
    )
    assert defaulted.status_code == 200, defaulted.text
    assert defaulted.json()["batch_size"] == 20

    declared_config = await _config(
        client,
        admin,
        provider_id,
        model_name="qwen3.7-text-embedding-flash",
        extra={"embedding_dimensions": 1024, "embedding_max_batch_size": 10},
        roles=["embedding"],
    )
    too_big = await client.put(
        f"{ROLES_API}/{ROLE_EMBEDDING}",
        headers=admin,
        json={
            "config_id": declared_config,
            "embedding_dimensions": 1024,
            "batch_size": 15,
        },
    )
    assert too_big.status_code == 422, too_big.text
    assert "10" in too_big.text

    declared_ok = await client.put(
        f"{ROLES_API}/{ROLE_EMBEDDING}",
        headers=admin,
        json={
            "config_id": declared_config,
            "embedding_dimensions": 1024,
            "batch_size": 10,
        },
    )
    assert declared_ok.status_code == 200, declared_ok.text
