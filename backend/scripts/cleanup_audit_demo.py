"""Remove the deleted audit demo's database rows.

Usage:
    uv run python scripts/cleanup_audit_demo.py                  # dry run
    uv run python scripts/cleanup_audit_demo.py --apply          # execute
    uv run python scripts/cleanup_audit_demo.py --apply --force  # also unbind the demo Skill

The demo code has been removed, so this script only cleans data seeded by it:
the ``audit-analyst`` Agent, ``audit-review`` Workflow, ``audit-system`` Prompt,
``audit-rules`` knowledge base, ``bank_transaction_audit`` Skill, its two native
tools, and the ``audit:read`` permission. Historical executions and audit logs
are intentionally left untouched.

Knowledge document deletion enqueues the normal index/storage cleanup jobs;
they run when the backend processes its job queue. Run with the backend stopped
if the database is a single-writer SQLite file.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sqlalchemy import delete, select  # noqa: E402
from sqlalchemy.exc import OperationalError  # noqa: E402

from app.core.contracts import UserContext  # noqa: E402
from app.core.exceptions import ConflictError  # noqa: E402
from app.infrastructure.database.registry import *  # noqa: E402,F401,F403
from app.infrastructure.database.session import get_session_factory  # noqa: E402
from app.modules.agent.models import Agent, AgentVersion  # noqa: E402
from app.modules.agent.service import AgentService  # noqa: E402
from app.modules.knowledge.models import Document, KnowledgeBase  # noqa: E402
from app.modules.knowledge.service import KnowledgeService  # noqa: E402
from app.modules.permission.models import Permission, RolePermission  # noqa: E402
from app.modules.prompt.models import Prompt  # noqa: E402
from app.modules.prompt.service import PromptService  # noqa: E402
from app.modules.skill.models import AgentSkillBinding, Skill  # noqa: E402
from app.modules.skill.service import SkillService  # noqa: E402
from app.modules.tool.models import Tool  # noqa: E402
from app.modules.workflow.models import Workflow  # noqa: E402
from app.modules.workflow.service import WorkflowService  # noqa: E402

AGENT_NAME = "audit-analyst"
WORKFLOW_NAME = "audit-review"
PROMPT_NAME = "audit-system"
KNOWLEDGE_BASE_NAME = "audit-rules"
SKILL_NAME = "bank_transaction_audit"
TOOL_NAMES = ("analyze_transactions", "generate_audit_report")
PERMISSION_CODE = "audit:read"


def system_actor() -> UserContext:
    return UserContext(
        user_id="system",
        username="system",
        display_name="System",
        is_superuser=True,
        roles=["admin"],
        permissions={"*"},
    )


def _collect_references(config: object, tools: set[str], skills: set[str]) -> None:
    if not isinstance(config, dict):
        return
    for key in ("tools", "tool_names"):
        for name in config.get(key) or []:
            if name in TOOL_NAMES:
                tools.add(name)
    for name in config.get("skill_names") or []:
        if name == SKILL_NAME:
            skills.add(name)


async def _references(db) -> tuple[set[str], set[str]]:
    tools: set[str] = set()
    skills: set[str] = set()
    for agent in await db.scalars(select(Agent)):
        _collect_references(agent.draft_config, tools, skills)
    for version in await db.scalars(select(AgentVersion)):
        _collect_references(version.config, tools, skills)
        _collect_references(version.snapshot, tools, skills)
    return tools, skills


async def _strip_references(db) -> int:
    """Remove demo tool/skill names from every Agent draft and version."""

    changed = 0

    def strip(config: object) -> tuple[dict, bool]:
        if not isinstance(config, dict):
            return {}, False
        updated = dict(config)
        touched = False
        for key in ("tools", "tool_names"):
            values = updated.get(key)
            if isinstance(values, list):
                filtered = [item for item in values if item not in TOOL_NAMES]
                if len(filtered) != len(values):
                    updated[key] = filtered
                    touched = True
        values = updated.get("skill_names")
        if isinstance(values, list):
            filtered = [item for item in values if item != SKILL_NAME]
            if len(filtered) != len(values):
                updated["skill_names"] = filtered
                touched = True
        skill_versions = updated.get("skill_versions")
        if isinstance(skill_versions, dict) and SKILL_NAME in skill_versions:
            updated["skill_versions"] = {
                key: value for key, value in skill_versions.items() if key != SKILL_NAME
            }
            touched = True
        return updated, touched

    for agent in await db.scalars(select(Agent)):
        updated, touched = strip(agent.draft_config)
        if touched:
            agent.draft_config = updated
            changed += 1
    for version in await db.scalars(select(AgentVersion)):
        updated, touched = strip(version.config)
        if touched:
            version.config = updated
            changed += 1
        updated, touched = strip(version.snapshot)
        if touched:
            version.snapshot = updated
            changed += 1
    if changed:
        await db.commit()
    return changed


async def _cleanup(apply: bool, force: bool) -> list[str]:
    actor = system_actor()
    removed: list[str] = []
    async with get_session_factory()() as db:
        agent = await db.scalar(select(Agent).where(Agent.name == AGENT_NAME))
        if agent is not None:
            removed.append(f"agent:{AGENT_NAME}")
            if apply:
                await AgentService(db).delete_agent(agent.id, actor)

        if apply and force:
            stripped = await _strip_references(db)
            if stripped:
                removed.append(f"agent-references:{stripped}")
        referenced_tools, referenced_skills = await _references(db)

        workflow = await db.scalar(select(Workflow).where(Workflow.name == WORKFLOW_NAME))
        if workflow is not None:
            removed.append(f"workflow:{WORKFLOW_NAME}")
            if apply:
                service = WorkflowService(db)
                if workflow.status == "published":
                    await service.disable(actor, workflow.id)
                await service.delete_workflow(actor, workflow.id)

        prompt = await db.scalar(select(Prompt).where(Prompt.name == PROMPT_NAME))
        if prompt is not None:
            removed.append(f"prompt:{PROMPT_NAME}")
            if apply:
                await PromptService(db).delete_prompt(prompt.id)

        bases = list(
            await db.scalars(select(KnowledgeBase).where(KnowledgeBase.name == KNOWLEDGE_BASE_NAME))
        )
        for base in bases:
            documents = list(
                await db.scalars(select(Document).where(Document.knowledge_base_id == base.id))
            )
            removed.append(f"knowledge-base:{base.id} ({len(documents)} documents)")
            if apply:
                service = KnowledgeService(db)
                for document in documents:
                    await service.admin_delete_document(
                        actor, document.id, purpose="remove deleted audit demo"
                    )
                await db.delete(base)
                await db.commit()

        skill = await db.scalar(select(Skill).where(Skill.name == SKILL_NAME))
        if skill is not None:
            bindings = list(
                await db.scalars(
                    select(AgentSkillBinding).where(AgentSkillBinding.skill_id == skill.id)
                )
            )
            if (bindings or referenced_skills) and not force:
                removed.append(
                    f"skill:{SKILL_NAME} (skipped: still referenced by Agents; "
                    "pass --force to unbind and strip references)"
                )
            else:
                removed.append(f"skill:{SKILL_NAME}")
                if apply:
                    if bindings:
                        removed.append(f"skill-bindings:{len(bindings)}")
                        await db.execute(
                            delete(AgentSkillBinding).where(
                                AgentSkillBinding.skill_id == skill.id
                            )
                        )
                        await db.commit()
                    try:
                        await SkillService(db).uninstall(skill.id, actor)
                    except ConflictError as exc:
                        removed[-1] += f" (skipped: {exc.message})"

        tools = list(
            await db.scalars(select(Tool).where(Tool.name.in_(TOOL_NAMES)))
        )
        if tools and referenced_tools and not force:
            for tool in tools:
                removed.append(
                    f"tool:{tool.name} (skipped: still referenced by Agents; "
                    "pass --force to strip references)"
                )
        else:
            for tool in tools:
                removed.append(f"tool:{tool.name}")
            if apply and tools:
                await db.execute(delete(Tool).where(Tool.id.in_([tool.id for tool in tools])))
                await db.commit()

        permission = await db.scalar(
            select(Permission).where(Permission.code == PERMISSION_CODE)
        )
        if permission is not None:
            removed.append(f"permission:{PERMISSION_CODE}")
            if apply:
                await db.execute(
                    delete(RolePermission).where(
                        RolePermission.permission_id == permission.id
                    )
                )
                await db.delete(permission)
                await db.commit()

    return removed


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--apply",
        action="store_true",
        help="delete the rows; without this flag the script only reports them",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="unbind the demo Skill and strip demo tool/skill references from Agents",
    )
    args = parser.parse_args()

    try:
        removed = await _cleanup(args.apply, args.force)
    except OperationalError as exc:
        if "no such table" in str(exc).lower():
            print("database has no platform schema; nothing to remove")
            return
        raise
    if not removed:
        print("no audit demo data found")
        return
    verb = "removed" if args.apply else "would remove"
    for item in removed:
        print(f"{verb}: {item}")
    if not args.apply:
        print("dry run; pass --apply to delete")


if __name__ == "__main__":
    asyncio.run(main())
