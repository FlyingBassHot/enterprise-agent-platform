"""Seed the built-in Deep Research workflow template.

The template is created and published only when no workflow with the same name
exists. Existing workflows are never updated: a user-owned draft with the same
name stays a draft, and a published workflow keeps its current version.

Service instances are passed in by the caller (application startup or the seed
script), so this module never creates database sessions.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.exc import IntegrityError

from app.core.contracts import UserContext
from app.core.exceptions import ConflictError
from app.modules.workflow.schemas import (
    WorkflowCreate,
    WorkflowDefinition,
    WorkflowNode,
)

DEEP_RESEARCH_NAME = "Deep Research"
DEEP_RESEARCH_DESCRIPTION = (
    "平台内置 Deep Research 模板：规划检索问题、抓取网页、多轮补缺，"
    "并生成带引用来源的结构化研究报告。"
)
DEEP_RESEARCH_CONFIG: dict[str, Any] = {
    "max_rounds": 2,
    "followup_queries": 2,
    "max_queries": 3,
    "results_per_query": 5,
    "max_sources": 4,
    "max_source_chars": 4000,
}

# Stable synthetic owner for platform-owned templates. The workflow owner does
# not need a local user row; superuser context only drives the seed operations.
SYSTEM_ACTOR_ID = "00000000-0000-0000-0000-000000000000"


def _value(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def system_actor() -> UserContext:
    return UserContext(
        user_id=SYSTEM_ACTOR_ID,
        username="system",
        display_name="Platform",
        is_superuser=True,
        tenant_id="default",
        permissions={"*"},
    )


def deep_research_definition() -> WorkflowDefinition:
    return WorkflowDefinition(
        nodes=[
            WorkflowNode(id="start", type="start", next="deep_research"),
            WorkflowNode(
                id="deep_research",
                type="deep_research",
                name="Deep Research",
                config=dict(DEEP_RESEARCH_CONFIG),
                next="end",
            ),
            WorkflowNode(id="end", type="end"),
        ],
        output="{{ research_report }}",
    )


async def seed_deep_research_template(
    workflow_service: Any,
    actor: UserContext | None = None,
) -> dict[str, Any] | None:
    """Create and publish the template once; return None when it already exists.

    An existing same-name workflow is deliberately left untouched, including a
    draft that the user has not published yet.
    """

    actor = actor or system_actor()
    existing = next(
        (
            workflow
            for workflow in await workflow_service.list_workflows(actor)
            if _value(workflow, "name") == DEEP_RESEARCH_NAME
        ),
        None,
    )
    if existing is not None:
        return None

    payload = WorkflowCreate(
        name=DEEP_RESEARCH_NAME,
        description=DEEP_RESEARCH_DESCRIPTION,
        definition=deep_research_definition(),
    )
    try:
        created = await workflow_service.create_workflow(actor, payload)
    except ConflictError:
        return None
    except IntegrityError:
        # Another process won the start-up race on the unique name.
        await workflow_service.db.rollback()
        if any(
            _value(workflow, "name") == DEEP_RESEARCH_NAME
            for workflow in await workflow_service.list_workflows(actor)
        ):
            return None
        raise

    published = await workflow_service.publish(actor, _value(created, "id"))
    return {
        "workflow_id": _value(published, "id"),
        "workflow_version": _value(published, "current_version"),
        "status": _value(published, "status"),
    }


__all__ = [
    "DEEP_RESEARCH_CONFIG",
    "DEEP_RESEARCH_DESCRIPTION",
    "DEEP_RESEARCH_NAME",
    "SYSTEM_ACTOR_ID",
    "deep_research_definition",
    "seed_deep_research_template",
    "system_actor",
]
