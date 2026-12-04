from __future__ import annotations

from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.infrastructure.database.base import Base
from app.modules.workflow.models import (  # noqa: F401  (register workflow tables)
    Workflow,
    WorkflowExecution,
    WorkflowVersion,
)
from app.modules.workflow.repository import WorkflowRepository
from app.modules.workflow.schemas import (
    WorkflowCreate,
    WorkflowDefinition,
    WorkflowNode,
    validate_definition,
)
from app.modules.workflow.seed import (
    DEEP_RESEARCH_CONFIG,
    DEEP_RESEARCH_NAME,
    SYSTEM_ACTOR_ID,
    deep_research_definition,
    seed_deep_research_template,
    system_actor,
)
from app.modules.workflow.service import WorkflowService

WORKFLOWS = "/api/v1/workflows"


@pytest.fixture
async def seed_db(tmp_path) -> Any:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'seed.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as session:
        yield session
    await engine.dispose()


def test_deep_research_definition_is_valid() -> None:
    definition = deep_research_definition()
    result = validate_definition(definition)
    assert result.valid, result.errors
    assert [node.type for node in definition.nodes] == [
        "start",
        "deep_research",
        "end",
    ]
    research = next(node for node in definition.nodes if node.type == "deep_research")
    assert research.next == "end"
    assert research.config == {
        "max_rounds": 2,
        "followup_queries": 2,
        "max_queries": 3,
        "results_per_query": 5,
        "max_sources": 4,
        "max_source_chars": 4000,
    }
    assert definition.output == "{{ research_report }}"


async def test_seed_creates_and_publishes_template_once(
    seed_db: AsyncSession,
) -> None:
    service = WorkflowService(seed_db)
    actor = system_actor()

    first = await seed_deep_research_template(service, actor)

    assert first is not None
    assert first["status"] == "published"
    assert first["workflow_version"] == 1
    repo = WorkflowRepository(seed_db)
    workflow = await repo.get_workflow_by_name(DEEP_RESEARCH_NAME)
    assert workflow is not None
    assert workflow.id == first["workflow_id"]
    assert workflow.status == "published"
    assert workflow.owner_id == SYSTEM_ACTOR_ID
    assert workflow.current_version == 1
    assert workflow.current_version_id is not None
    assert workflow.draft_definition == deep_research_definition().model_dump(
        mode="json"
    )
    versions = await repo.list_versions(workflow.id)
    assert len(versions) == 1
    assert versions[0].status == "published"
    assert versions[0].definition == deep_research_definition().model_dump(mode="json")

    second = await seed_deep_research_template(service, actor)

    assert second is None
    assert len(await repo.list_versions(workflow.id)) == 1
    refreshed = await repo.get_workflow_by_name(DEEP_RESEARCH_NAME)
    assert refreshed is not None
    assert refreshed.current_version == 1


async def test_existing_same_name_draft_is_left_untouched(
    seed_db: AsyncSession,
) -> None:
    service = WorkflowService(seed_db)
    actor = system_actor()
    draft_definition = WorkflowDefinition(
        nodes=[
            WorkflowNode(id="start", type="start", next="end"),
            WorkflowNode(id="end", type="end"),
        ]
    )
    draft = await service.create_workflow(
        actor,
        WorkflowCreate(
            name=DEEP_RESEARCH_NAME,
            description="user-owned draft",
            definition=draft_definition,
        ),
    )

    result = await seed_deep_research_template(service, actor)

    assert result is None
    repo = WorkflowRepository(seed_db)
    stored = await repo.get_workflow_by_name(DEEP_RESEARCH_NAME)
    assert stored is not None
    assert stored.id == draft.id
    assert stored.status == "draft"
    assert stored.current_version == 0
    assert stored.current_version_id is None
    assert stored.description == "user-owned draft"
    assert stored.draft_definition == draft_definition.model_dump(mode="json")
    assert await repo.list_versions(stored.id) == []


async def test_app_startup_seeds_published_template(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    response = await client.get(WORKFLOWS, headers=admin)
    assert response.status_code == 200, response.text
    templates = [
        item for item in response.json() if item["name"] == DEEP_RESEARCH_NAME
    ]
    assert len(templates) == 1
    template = templates[0]
    assert template["status"] == "published"
    assert template["current_version"] == 1
    assert template["definition"]["output"] == "{{ research_report }}"
    research = next(
        node
        for node in template["definition"]["nodes"]
        if node["type"] == "deep_research"
    )
    assert research["config"] == DEEP_RESEARCH_CONFIG


def test_system_actor_is_superuser() -> None:
    actor = system_actor()
    assert actor.user_id == SYSTEM_ACTOR_ID
    assert actor.is_superuser is True
    assert actor.has("workflows:write")
    assert actor.has("workflows:publish")
