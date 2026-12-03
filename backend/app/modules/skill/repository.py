from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.skill.models import (
    AgentSkillBinding,
    Skill,
    SkillDependency,
    SkillInstallEvent,
    SkillVersion,
)


class SkillRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    # ------------------------------------------------------------------- skills

    async def list_skills(self) -> list[Skill]:
        return list((await self.db.scalars(select(Skill).order_by(Skill.name))).all())

    async def list_by_scope(self, scope_id: str) -> list[Skill]:
        return list(
            (
                await self.db.scalars(
                    select(Skill).where(Skill.scope_id == scope_id).order_by(Skill.name)
                )
            ).all()
        )

    async def get(self, skill_id: str) -> Skill | None:
        return await self.db.get(Skill, skill_id)

    async def get_by_name(self, name: str, scope_id: str | None = None) -> Skill | None:
        stmt = select(Skill).where(Skill.name == name)
        if scope_id is not None:
            stmt = stmt.where(Skill.scope_id == scope_id)
        rows = list((await self.db.scalars(stmt.order_by(Skill.scope_id))).all())
        if len(rows) > 1:
            public = next((row for row in rows if row.scope_id == "public"), None)
            return public or rows[0]
        return rows[0] if rows else None

    async def list_by_name(self, name: str) -> list[Skill]:
        return list(
            (await self.db.scalars(select(Skill).where(Skill.name == name))).all()
        )

    async def get_by_scope_name(self, scope_id: str, name: str) -> Skill | None:
        return await self.db.scalar(
            select(Skill).where(Skill.scope_id == scope_id, Skill.name == name)
        )

    async def get_many_by_names(self, names: Sequence[str]) -> dict[str, Skill]:
        if not names:
            return {}
        rows = await self.db.scalars(select(Skill).where(Skill.name.in_(list(names))))
        found: dict[str, Skill] = {}
        for row in rows:
            current = found.get(row.name)
            # Ambiguous legacy names resolve to the public scope first.
            if current is None or (current.scope_id != "public" and row.scope_id == "public"):
                found[row.name] = row
        return found

    async def get_many_by_ids(self, skill_ids: Sequence[str]) -> dict[str, Skill]:
        if not skill_ids:
            return {}
        rows = await self.db.scalars(select(Skill).where(Skill.id.in_(list(skill_ids))))
        return {row.id: row for row in rows}

    # ----------------------------------------------------------------- versions

    async def latest_version(self, skill_id: str) -> SkillVersion | None:
        """Highest revision, used when deciding the next immutable version."""

        return await self.db.scalar(
            select(SkillVersion)
            .where(SkillVersion.skill_id == skill_id)
            .order_by(SkillVersion.version.desc())
            .limit(1)
        )

    async def max_version(self, skill_id: str) -> int:
        latest = await self.latest_version(skill_id)
        return latest.version if latest is not None else 0

    async def active_version(self, skill: Skill) -> SkillVersion | None:
        """The version an Agent or API should read unless it pins another one."""

        if skill.current_version:
            row = await self.db.scalar(
                select(SkillVersion).where(
                    SkillVersion.skill_id == skill.id,
                    SkillVersion.version == skill.current_version,
                )
            )
            if row is not None:
                return row
        return await self.latest_version(skill.id)

    async def latest_versions(self) -> dict[str, SkillVersion]:
        rows = await self.db.scalars(
            select(SkillVersion).order_by(SkillVersion.skill_id, SkillVersion.version)
        )
        latest: dict[str, SkillVersion] = {}
        for row in rows:
            latest[row.skill_id] = row
        return latest

    async def versions_for(self, skill_ids: Sequence[str]) -> dict[str, SkillVersion]:
        if not skill_ids:
            return {}
        rows = await self.db.scalars(
            select(SkillVersion)
            .where(SkillVersion.skill_id.in_(list(skill_ids)))
            .order_by(SkillVersion.skill_id, SkillVersion.version)
        )
        latest: dict[str, SkillVersion] = {}
        for row in rows:
            latest[row.skill_id] = row
        return latest

    async def version_by_hash(self, skill_id: str, content_hash: str) -> SkillVersion | None:
        return await self.db.scalar(
            select(SkillVersion).where(
                SkillVersion.skill_id == skill_id,
                SkillVersion.content_hash == content_hash,
            )
        )

    async def version_by_number(self, skill_id: str, version: int) -> SkillVersion | None:
        return await self.db.scalar(
            select(SkillVersion).where(
                SkillVersion.skill_id == skill_id, SkillVersion.version == version
            )
        )

    async def version_by_id(self, version_id: str) -> SkillVersion | None:
        return await self.db.get(SkillVersion, version_id)

    async def list_versions(self, skill_id: str) -> list[SkillVersion]:
        return list(
            (
                await self.db.scalars(
                    select(SkillVersion)
                    .where(SkillVersion.skill_id == skill_id)
                    .order_by(SkillVersion.version)
                )
            ).all()
        )

    def add_version(self, version: SkillVersion) -> None:
        self.db.add(version)

    # ------------------------------------------------------------- dependencies

    async def list_dependencies(self, skill_id: str) -> list[SkillDependency]:
        return list(
            (
                await self.db.scalars(
                    select(SkillDependency)
                    .where(SkillDependency.skill_id == skill_id)
                    .order_by(SkillDependency.kind, SkillDependency.ref)
                )
            ).all()
        )

    def add_dependency(self, dependency: SkillDependency) -> None:
        self.db.add(dependency)

    # ----------------------------------------------------------------- bindings

    async def bindings_for_agent(self, agent_id: str) -> list[AgentSkillBinding]:
        return list(
            (
                await self.db.scalars(
                    select(AgentSkillBinding)
                    .where(AgentSkillBinding.agent_id == agent_id)
                    .order_by(AgentSkillBinding.created_at)
                )
            ).all()
        )

    async def bindings_for_skill(self, skill_id: str) -> list[AgentSkillBinding]:
        return list(
            (
                await self.db.scalars(
                    select(AgentSkillBinding)
                    .where(AgentSkillBinding.skill_id == skill_id)
                    .order_by(AgentSkillBinding.created_at)
                )
            ).all()
        )

    async def get_binding(self, agent_id: str, skill_id: str) -> AgentSkillBinding | None:
        return await self.db.scalar(
            select(AgentSkillBinding).where(
                AgentSkillBinding.agent_id == agent_id,
                AgentSkillBinding.skill_id == skill_id,
            )
        )

    # ------------------------------------------------------------------ history

    async def list_events(self, skill_id: str, limit: int = 50) -> list[SkillInstallEvent]:
        return list(
            (
                await self.db.scalars(
                    select(SkillInstallEvent)
                    .where(SkillInstallEvent.skill_id == skill_id)
                    .order_by(SkillInstallEvent.created_at.desc())
                    .limit(limit)
                )
            ).all()
        )
