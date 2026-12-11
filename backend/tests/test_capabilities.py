from __future__ import annotations

from uuid import uuid4

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.contracts import ToolInvocation, UserContext
from app.modules.capability.service import (
    CapabilityCategory,
    CapabilityContext,
    CapabilityDescriptor,
    CapabilityService,
    CapabilityStatus,
    KnowledgeCapabilityProvider,
)
from app.modules.knowledge.models import KnowledgeBase
from app.modules.knowledge.service import ensure_personal_base
from app.modules.permission.service import PermissionService
from app.modules.tool.builtin import BASELINE_TOOL_NAMES, CAPABILITIES_TOOL_NAME
from app.modules.tool.service import ToolService
from tests.test_agents import create_agent, create_model_config, create_prompt

API = "/api/v1"


async def _published_agent(client: AsyncClient, admin: dict[str, str]) -> dict:
    config_id = await create_model_config(client, admin)
    prompt_bundle = await create_prompt(client, admin)
    agent = await create_agent(
        client,
        admin,
        config_id=config_id,
        prompt_id=prompt_bundle["prompt"]["id"],
    )
    published = await client.post(
        f"{API}/agents/{agent['id']}/publish", headers=admin
    )
    assert published.status_code == 200, published.text
    return published.json()


async def _actor(db: AsyncSession) -> UserContext:
    permissions = PermissionService(db)
    user = await permissions.repo.get_user_by_username("admin")
    assert user is not None
    return await permissions.load_context(user.id)


async def test_capability_tool_is_baseline_and_queries_only_when_called(
    client: AsyncClient,
    admin: dict[str, str],
    db: AsyncSession,
    monkeypatch,
) -> None:
    from app.modules.capability import service as capability_service

    assert CAPABILITIES_TOOL_NAME in BASELINE_TOOL_NAMES
    agent = await _published_agent(client, admin)
    actor = await _actor(db)
    monkeypatch.setattr(capability_service.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(capability_service.get_settings(), "ocr_enabled", True)
    monkeypatch.setattr(capability_service.get_settings(), "ocr_languages", "eng")

    result = await ToolService(db).execute(
        ToolInvocation(
            tool_name=CAPABILITIES_TOOL_NAME,
            arguments={"category": "document", "query": "扫描 PDF OCR"},
            user_id=actor.user_id,
            agent_id=agent["id"],
        ),
        actor,
    )

    assert result.ok is True, result.error
    output = result.output
    assert output["observed_at"]
    assert output["category"] == "document"
    capabilities = {item["id"]: item for item in output["capabilities"]}
    assert capabilities["document.pdf_ocr"]["status"] == "available"
    assert capabilities["document.pdf_ocr"]["constraints"]["languages"] == "eng"


async def test_capability_tool_reports_disabled_capabilities(
    client: AsyncClient,
    admin: dict[str, str],
    db: AsyncSession,
    monkeypatch,
) -> None:
    from app.modules.capability import service as capability_service

    agent = await _published_agent(client, admin)
    actor = await _actor(db)
    settings = capability_service.get_settings()
    monkeypatch.setattr(settings, "ocr_enabled", False)
    monkeypatch.setattr(settings, "browser_enabled", False)

    result = await ToolService(db).execute(
        ToolInvocation(
            tool_name=CAPABILITIES_TOOL_NAME,
            arguments={"query": "OCR 浏览器"},
            user_id=actor.user_id,
            agent_id=agent["id"],
        ),
        actor,
    )

    assert result.ok is True, result.error
    capabilities = {item["id"]: item for item in result.output["capabilities"]}
    assert capabilities["document.pdf_ocr"]["status"] == "unavailable"
    assert capabilities["document.pdf_ocr"]["reason"]
    assert capabilities["runtime.browser"]["status"] == "unavailable"


async def test_capability_summary_does_not_return_full_list(
    client: AsyncClient,
    admin: dict[str, str],
    db: AsyncSession,
) -> None:
    agent = await _published_agent(client, admin)
    actor = await _actor(db)

    result = await ToolService(db).execute(
        ToolInvocation(
            tool_name=CAPABILITIES_TOOL_NAME,
            arguments={},
            user_id=actor.user_id,
            agent_id=agent["id"],
        ),
        actor,
    )

    assert result.ok is True, result.error
    assert result.output["capabilities"] == []
    categories = {item["category"]: item for item in result.output["categories"]}
    assert "document" in categories
    assert "runtime" in categories
    assert categories["document"]["count"] >= 2


class _RecordingProvider:
    def __init__(self, category: CapabilityCategory) -> None:
        self.category = category
        self.calls = 0

    async def resolve(self, ctx) -> list[CapabilityDescriptor]:
        self.calls += 1
        return [
            CapabilityDescriptor(
                id=f"{self.category.value}.test",
                category=self.category,
                title="test",
                status=CapabilityStatus.AVAILABLE,
            )
        ]


async def test_resolver_runs_only_the_requested_provider(
    client: AsyncClient,
    admin: dict[str, str],
    db: AsyncSession,
) -> None:
    agent = await _published_agent(client, admin)
    actor = await _actor(db)
    document = _RecordingProvider(CapabilityCategory.DOCUMENT)
    runtime = _RecordingProvider(CapabilityCategory.RUNTIME)
    service = CapabilityService(db, providers=(document, runtime))  # type: ignore[arg-type]

    result = await service.query(
        user=actor,
        agent_id=agent["id"],
        category="document",
    )

    assert document.calls == 1
    assert runtime.calls == 0
    assert [item["id"] for item in result["capabilities"]] == ["document.test"]


async def test_capability_model_uses_execution_model_override(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    from app.modules.execution.models import AgentExecution

    agent = await _published_agent(client, admin)
    actor = await _actor(db)
    override_id = await create_model_config(client, admin)
    override = await client.get(f"{API}/model-configs/{override_id}", headers=admin)
    assert override.status_code == 200, override.text
    override_provider = override.json()["provider_name"]

    execution = AgentExecution(
        id=str(uuid4()),
        agent_id=agent["id"],
        agent_version_id=agent["current_version_id"],
        agent_version=agent["current_version"] or 1,
        user_id=actor.user_id,
        mode="agent",
        status="running",
        input_text="which model?",
        input_payload={"model_config_id": override_id},
    )
    db.add(execution)
    await db.commit()

    result = await CapabilityService(db).query(
        user=actor, execution_id=execution.id, category="model"
    )
    capabilities = {item["id"]: item for item in result["capabilities"]}
    constraints = capabilities["model.current"]["constraints"]
    assert constraints["config_id"] == override_id
    assert constraints["provider"] == override_provider
    assert constraints["model"] == "mock-agent"

    filtered = await CapabilityService(db).query(
        user=actor,
        execution_id=execution.id,
        category="model",
        query="当前模型名称和供应商",
    )
    assert "model.current" in [item["id"] for item in filtered["capabilities"]]


async def test_knowledge_capability_uses_personal_library_without_old_names(
    db: AsyncSession,
) -> None:
    from app.infrastructure.database.session import init_db
    from tests.test_runtime import USER, make_snapshot

    await init_db()
    personal = await ensure_personal_base(
        db, user_id=USER.user_id, username=USER.username
    )
    secret = KnowledgeBase(
        name="legacy-other-owner-secret-base",
        owner_id="another-user",
        tenant_id=USER.tenant_id,
        access_scope="private",
        status="active",
    )
    db.add(secret)
    await db.commit()

    ctx = CapabilityContext(
        user=USER,
        agent=make_snapshot(
            retrieval_enabled=True,
            knowledge_base_ids=["legacy-old-binding", secret.id],
        ),
        execution_id=None,
        workspace_path=None,
        workspace_writable=False,
        settings=get_settings(),
        db=db,
    )
    descriptors = await KnowledgeCapabilityProvider().resolve(ctx)
    descriptor = descriptors[0]
    assert descriptor.status == CapabilityStatus.AVAILABLE
    assert descriptor.constraints["personal_library"] is True
    serialized = descriptor.model_dump_json()
    assert "legacy-old-binding" not in serialized
    assert "legacy-other-owner-secret-base" not in serialized
    assert personal.id not in serialized

    disabled_ctx = CapabilityContext(
        user=USER,
        agent=make_snapshot(retrieval_enabled=False),
        execution_id=None,
        workspace_path=None,
        workspace_writable=False,
        settings=get_settings(),
        db=db,
    )
    descriptors = await KnowledgeCapabilityProvider().resolve(disabled_ctx)
    assert descriptors[0].status == CapabilityStatus.UNAVAILABLE
