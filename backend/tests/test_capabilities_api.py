from __future__ import annotations

import pytest
from httpx import AsyncClient

from app.modules.capability import service as capability_service
from app.modules.runtime.platform_prompt import (
    PLATFORM_KERNEL_PROMPT,
    PLATFORM_KERNEL_VERSION,
)
from tests.test_agents import create_agent, create_model_config, create_prompt, create_user

API = "/api/v1"


@pytest.fixture(autouse=True)
async def _fresh_db_pool() -> None:
    """Drop pooled SQLite connections bound to a previous test event loop."""
    from app.infrastructure.database.session import get_engine

    await get_engine().dispose(close=False)


async def test_capabilities_summary_shape(client: AsyncClient, admin: dict[str, str]) -> None:
    response = await client.get(f"{API}/capabilities", headers=admin)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["observed_at"]
    assert body["capabilities"] == []
    assert body["categories"]
    assert all(item["count"] > 0 for item in body["categories"])
    assert isinstance(body["provider_errors"], dict)
    assert body["truncated"] is False


async def test_capabilities_category_and_query_filter(
    client: AsyncClient, admin: dict[str, str], monkeypatch
) -> None:
    monkeypatch.setattr(capability_service.get_settings(), "ocr_enabled", True)
    response = await client.get(
        f"{API}/capabilities",
        headers=admin,
        params={"category": "document", "query": "OCR"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["category"] == "document"
    assert body["query"] == "OCR"
    assert body["truncated"] is False
    assert body["capabilities"]
    assert {item["category"] for item in body["capabilities"]} == {"document"}
    assert {item["id"] for item in body["capabilities"]} == {"document.pdf_ocr"}


async def test_capabilities_unavailable_filter_and_provider_errors(
    client: AsyncClient, admin: dict[str, str], monkeypatch
) -> None:
    settings = capability_service.get_settings()
    monkeypatch.setattr(settings, "ocr_enabled", False)

    response = await client.get(
        f"{API}/capabilities",
        headers=admin,
        params={"category": "document", "query": "OCR", "include_unavailable": "false"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["capabilities"] == []

    response = await client.get(
        f"{API}/capabilities", headers=admin, params={"category": "document"}
    )
    assert response.status_code == 200, response.text
    items = {item["id"]: item for item in response.json()["capabilities"]}
    assert items["document.pdf_ocr"]["status"] == "unavailable"
    assert items["document.pdf_ocr"]["reason"]

    async def boom(self, ctx):
        raise RuntimeError("probe failed")

    monkeypatch.setattr(capability_service.DocumentCapabilityProvider, "resolve", boom)
    response = await client.get(
        f"{API}/capabilities", headers=admin, params={"category": "document"}
    )
    assert response.status_code == 200, response.text
    assert response.json()["provider_errors"]["document"] == "RuntimeError: probe failed"


async def test_capabilities_invalid_category_is_4xx(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    response = await client.get(
        f"{API}/capabilities", headers=admin, params={"category": "not-a-category"}
    )
    assert response.status_code == 422, response.text


async def test_capabilities_requires_authentication(client: AsyncClient) -> None:
    response = await client.get(f"{API}/capabilities")
    assert response.status_code == 401, response.text


async def test_capability_manifest_shape_and_metadata(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    response = await client.get(f"{API}/capabilities/manifest", headers=admin)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["manifest_version"] == "1"
    assert body["generated_at"]
    assert body["provider_errors"] == {}

    capabilities = body["capabilities"]
    items = {item["id"]: item for item in capabilities}
    expected = {
        "document.parsing",
        "document.pdf_ocr",
        "runtime.browser",
        "runtime.code_sandbox",
        "runtime.web_search",
        "runtime.web_fetch",
        "knowledge.retrieval",
        "workspace.current",
        "model.runtime",
        "model.tool_calling",
        "memory.long_term",
        "skill.registry",
    }
    assert expected <= set(items)
    assert {item["category"] for item in capabilities} == {
        "document",
        "tool",
        "skill",
        "knowledge",
        "workspace",
        "runtime",
        "model",
        "memory",
    }

    for item in capabilities:
        assert item["title"]
        assert item["version"]
        assert isinstance(item["dependencies"], list)
        assert isinstance(item["required_permissions"], list)
        assert item["approval_policy"] in {"none", "runtime_policy", "user_approval"}
        if item["health"] is not None:
            assert item["health"]["status"] == item["status"]
            assert item["health"]["probe"]

    browser = items["runtime.browser"]
    assert browser["approval_policy"] == "user_approval"
    assert "binary.chromium" in browser["dependencies"]
    assert "tools:execute" not in browser["required_permissions"]
    assert items["document.pdf_ocr"]["dependencies"] == [
        "artifact.storage",
        "binary.tesseract",
        "binary.pdftoppm",
    ]


async def test_capability_manifest_requires_authentication(client: AsyncClient) -> None:
    response = await client.get(f"{API}/capabilities/manifest")
    assert response.status_code == 401, response.text


async def test_capability_manifest_health_matches_disabled_capabilities(
    client: AsyncClient, admin: dict[str, str], monkeypatch
) -> None:
    settings = capability_service.get_settings()
    monkeypatch.setattr(settings, "ocr_enabled", False)
    monkeypatch.setattr(settings, "browser_enabled", False)

    manifest = await client.get(f"{API}/capabilities/manifest", headers=admin)
    assert manifest.status_code == 200, manifest.text
    manifest_items = {item["id"]: item for item in manifest.json()["capabilities"]}
    for capability_id in ("document.pdf_ocr", "runtime.browser"):
        item = manifest_items[capability_id]
        assert item["status"] == "unavailable"
        assert item["reason"]
        assert item["health"]["status"] == "unavailable"
        assert item["health"]["detail"] == item["reason"]

    query = await client.get(
        f"{API}/capabilities", headers=admin, params={"category": "runtime"}
    )
    assert query.status_code == 200, query.text
    query_items = {item["id"]: item for item in query.json()["capabilities"]}
    assert query_items["runtime.browser"]["status"] == "unavailable"
    assert query_items["runtime.browser"]["reason"] == manifest_items["runtime.browser"]["reason"]
    assert query_items["runtime.browser"]["approval_policy"] == "user_approval"


async def test_capabilities_agent_authorization(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    config_id = await create_model_config(client, admin)
    prompt_bundle = await create_prompt(client, admin)
    _, owner, _ = await create_user(client, admin, role="admin")
    _, other, _ = await create_user(client, admin, role="user")
    agent = await create_agent(
        client, owner, config_id=config_id, prompt_id=prompt_bundle["prompt"]["id"]
    )

    allowed = await client.get(
        f"{API}/capabilities",
        headers=owner,
        params={"agent_id": agent["id"], "category": "tool"},
    )
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["capabilities"]

    denied = await client.get(
        f"{API}/capabilities", headers=other, params={"agent_id": agent["id"]}
    )
    assert denied.status_code == 403, denied.text

    # Administrator rights do not widen agent ownership.
    admin_denied = await client.get(
        f"{API}/capabilities", headers=admin, params={"agent_id": agent["id"]}
    )
    assert admin_denied.status_code == 403, admin_denied.text

    missing = await client.get(
        f"{API}/capabilities", headers=admin, params={"agent_id": "does-not-exist"}
    )
    assert missing.status_code == 404, missing.text


async def test_kernel_prompt_endpoint(client: AsyncClient, admin: dict[str, str]) -> None:
    response = await client.get(f"{API}/capabilities/kernel", headers=admin)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body == {
        "version": PLATFORM_KERNEL_VERSION,
        "prompt": PLATFORM_KERNEL_PROMPT,
    }

    unauthenticated = await client.get(f"{API}/capabilities/kernel")
    assert unauthenticated.status_code == 401, unauthenticated.text
