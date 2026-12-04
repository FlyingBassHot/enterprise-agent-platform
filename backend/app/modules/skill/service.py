from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.contracts import SkillContext, SkillGateway, UserContext
from app.core.exceptions import (
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from app.core.logging import get_logger
from app.modules.permission.service import PermissionService
from app.modules.skill.exceptions import SkillDependencyError
from app.modules.skill.installer import SkillInstaller, system_actor
from app.modules.skill.models import (
    AgentSkillBinding,
    Skill,
    SkillDependency,
    SkillInstallEvent,
    SkillVersion,
)
from app.modules.skill.repository import SkillRepository
from app.modules.skill.schemas import (
    SkillDependencyOut,
    SkillDetailOut,
    SkillOut,
    SkillVersionOut,
)
from app.modules.skill.store import SkillStore, default_builtin_dir

logger = get_logger(__name__)

TOKEN_CHARS_PER_TOKEN = 4  # documented estimate used for L2 context accounting
SKILL_DISPLAY_NAME_MAX_LENGTH = 120


def _declared_version(latest: SkillVersion | None, fallback: int = 1) -> str:
    if latest is not None and latest.snapshot:
        declared = latest.snapshot.get("version")
        if isinstance(declared, str | int | float) and str(declared).strip():
            return str(declared)
    return str(fallback)


def _terms(text: str) -> set[str]:
    lowered = (text or "").casefold()
    words = {item for item in re.findall(r"[a-z0-9_]{2,}", lowered)}
    cjk = re.findall(r"[\u4e00-\u9fff]{2,}", lowered)
    for run in cjk:
        words.add(run)
        words.update(run[index : index + 2] for index in range(len(run) - 1))
    return words


def _skill_tags(skill: Skill) -> list[str]:
    metadata = skill.metadata_json or {}
    tags: list[str] = []
    raw = metadata.get("tags")
    if isinstance(raw, list):
        tags.extend(str(item) for item in raw)
    for key in ("when_to_use", "scenario", "domain"):
        value = metadata.get(key)
        if isinstance(value, str) and value:
            tags.append(value)
    return tags


def _scope_owner(scope_id: str) -> tuple[str, str] | None:
    kind, _, value = (scope_id or "").partition(":")
    if kind in {"private", "tenant"} and value:
        return kind, value
    return None


class SkillService(SkillGateway):
    """Unified Skill Manager.

    The managed filesystem root is the only place runtime code reads skill
    content from. ``scan_root`` is retained only for the legacy ``sync`` entry
    point; all writes flow through :class:`SkillInstaller`.
    """

    def __init__(
        self,
        db: AsyncSession,
        scan_root: Path | None = None,
        root: Path | None = None,
    ) -> None:
        self.db = db
        self.repo = SkillRepository(db)
        self.scan_root = Path(scan_root).resolve() if scan_root is not None else None
        self.store = SkillStore(root)
        self.installer = SkillInstaller(db, store=self.store)

    # -------------------------------------------------------------------- sync

    async def sync(self, actor: UserContext) -> list[SkillOut]:
        """Compatibility entry point: seed builtins or import a legacy root."""

        self._require(actor, "skills:write")
        if self.scan_root is not None:
            await self.installer.install_directory(
                self.scan_root,
                actor=actor,
                scope_id="public",
                source_kind="imported",
                enable=None,
            )
        else:
            await self.installer.seed_builtin(actor=actor)
        return await self.list_skills(actor)

    async def bootstrap(self, *, migrate: bool | None = None) -> None:
        """Startup hook: seed builtin packages and optionally migrate legacy data."""

        settings = get_settings()
        actor = system_actor()
        if settings.skill_auto_seed:
            await self.installer.seed_builtin(actor=actor)
        if migrate if migrate is not None else settings.skill_auto_migrate:
            from app.modules.skill.legacy import SkillMigration

            migration = SkillMigration(self.db, store=self.store)
            await migration.run(actor=actor, backup=settings.skill_migration_backup)

    # ----------------------------------------------------------------- queries

    async def list_skills(self, actor: UserContext) -> list[SkillOut]:
        skills = [
            skill
            for skill in await self.repo.list_skills()
            if self._can_access(skill, actor)
        ]
        latest_versions = await self.repo.latest_versions()
        return [self._out(skill, latest_versions.get(skill.id)) for skill in skills]

    async def list_index(
        self,
        actor: UserContext,
        *,
        agent_id: str | None = None,
        query: str | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """L1 index: metadata only, never instructions."""

        candidates = await self._candidates(actor, agent_id=agent_id)
        scored = self._rank(candidates, query)
        if limit is not None:
            scored = scored[: max(0, limit)]
        return [
            {
                "id": skill.id,
                "name": skill.name,
                "description": skill.description,
                "version": _declared_version(version, skill.current_version or 1),
                "current_version": skill.current_version,
                "enabled": skill.enabled,
                "source": skill.source,
                "scope_id": skill.scope_id,
                "tags": _skill_tags(skill),
                "estimated_tokens": max(
                    1, len((version.content if version else "") or "") // TOKEN_CHARS_PER_TOKEN
                ),
                "score": score,
            }
            for score, skill, version in scored
        ]

    async def get_skill(
        self, skill_id_or_name: str, actor: UserContext | None = None
    ) -> SkillDetailOut:
        skill = await self._get_accessible(skill_id_or_name, actor)
        latest = await self.repo.active_version(skill)
        dependencies = await self.repo.list_dependencies(skill.id)
        files: list[str] = []
        references: list[str] = []
        if latest is not None and latest.package_path:
            try:
                files = [relative for relative, _ in self.store.read(latest.package_path)]
                references = self.store.reference_files(latest.package_path)
            except Exception:  # noqa: BLE001 - a missing package must not hide metadata
                logger.warning(
                    "skill package missing on disk",
                    extra={"event": "skill_package_missing", "skill": skill.name},
                )
        return self._detail_out(skill, latest, dependencies, files=files, references=references)

    async def list_versions(
        self, skill_id_or_name: str, actor: UserContext | None = None
    ) -> list[SkillVersionOut]:
        skill = await self._get_accessible(skill_id_or_name, actor)
        return [
            SkillVersionOut.model_validate(row)
            for row in await self.repo.list_versions(skill.id)
        ]

    async def list_events(
        self, skill_id_or_name: str, actor: UserContext | None = None
    ) -> list[dict[str, Any]]:
        skill = await self._get_accessible(skill_id_or_name, actor)
        return [
            {
                "id": event.id,
                "action": event.action,
                "status": event.status,
                "version": event.version,
                "source_ref": event.source_ref,
                "actor_id": event.actor_id,
                "detail": event.detail,
                "created_at": event.created_at,
            }
            for event in await self.repo.list_events(skill.id)
        ]

    # ----------------------------------------------------------------- install

    async def preview(
        self,
        source: str,
        actor: UserContext,
        *,
        select: list[str] | None = None,
        scope_id: str = "public",
    ) -> list[dict[str, Any]]:
        self._require(actor, "skills:write")
        self._authorize_scope(scope_id, actor)
        previews = await self.installer.preview(
            source, actor=actor, select=select, scope_id=scope_id
        )
        return [
            {
                "name": item.name,
                "declared_version": item.declared_version,
                "description": item.description,
                "content_hash": item.content_hash,
                "files": item.files,
                "origin": item.origin,
                "conflict": item.conflict,
                "metadata": item.metadata,
            }
            for item in previews
        ]

    async def install(
        self,
        source: str,
        actor: UserContext,
        *,
        scope_id: str = "public",
        enable: bool | None = None,
        bind_agents: Sequence[str] = (),
        select: list[str] | None = None,
        metadata_overrides: dict[str, Any] | None = None,
    ) -> list[SkillOut]:
        self._require(actor, "skills:write")
        self._authorize_scope(scope_id, actor)
        overrides = dict(metadata_overrides or {})
        if scope_id.startswith("private:"):
            overrides.setdefault("owner_id", scope_id.split(":", 1)[1])
        results = await self.installer.install(
            source,
            actor=actor,
            scope_id=scope_id,
            enable=enable,
            select=select,
            source_kind="builtin" if scope_id == "public" and source.startswith("builtin:") else "imported",
            metadata_overrides=overrides or None,
            source_meta={"source_type": "local", "repository": "", "ref": None, "commit_sha": "", "subpath": source},
            review_status="approved" if enable else "pending",
        )
        for result in results:
            for agent_ref in bind_agents:
                await self.bind(
                    agent_ref,
                    result.skill.id,
                    actor,
                    enabled=True,
                    commit=False,
                )
        await self.db.commit()
        return [self._out(result.skill, result.version) for result in results]

    async def update(self, skill_id_or_name: str, actor: UserContext) -> SkillOut:
        self._require(actor, "skills:write")
        skill = await self._get_accessible(skill_id_or_name, actor)
        self._authorize_scope(skill.scope_id, actor)
        source = self._update_source(skill)
        preserve = {
            key: value
            for key, value in (skill.metadata_json or {}).items()
            if key not in {"install_source", "source_ref"}
        }
        results = await self.installer.install(
            source,
            actor=actor,
            scope_id=skill.scope_id,
            enable=None,
            select=[skill.name],
            source_kind=skill.source,
            metadata_overrides=preserve or None,
            review_status=skill.review_status,
        )
        if not results:
            raise ValidationError(f"Source no longer provides skill {skill.name}")
        for result in results:
            if result.skill.id != skill.id:
                raise ValidationError("Skill source name resolved to a different skill")
        await self.db.commit()
        refreshed = await self.repo.get(skill.id)
        assert refreshed is not None
        return self._out(refreshed, await self.repo.active_version(refreshed))

    async def rollback(
        self, skill_id_or_name: str, version_number: int, actor: UserContext
    ) -> SkillOut:
        self._require(actor, "skills:write")
        skill = await self._get_accessible(skill_id_or_name, actor)
        self._authorize_scope(skill.scope_id, actor)
        version = await self.repo.version_by_number(skill.id, int(version_number))
        if version is None:
            raise NotFoundError(f"Skill version {version_number} not found")
        if not version.package_path or not self.store.resolve(version.package_path).is_dir():
            raise ValidationError(
                f"Skill version {version_number} has no reproducible package on disk"
            )
        snapshot = version.snapshot or {}
        skill.current_version = version.version
        skill.content_hash = version.content_hash
        skill.package_path = version.package_path
        skill.source_ref = version.source_ref
        skill.description = str(snapshot.get("description") or skill.description)
        skill.required_tools = list(snapshot.get("required_tools") or [])
        skill.required_permissions = list(snapshot.get("required_permissions") or [])
        skill.inputs = list(snapshot.get("inputs") or [])
        skill.outputs = list(snapshot.get("outputs") or [])
        skill.metadata_json = dict(snapshot.get("metadata") or {})
        self.db.add(
            SkillInstallEvent(
                skill_id=skill.id,
                version=version.version,
                action="rollback",
                status="ok",
                source_ref=version.source_ref,
                actor_id=actor.user_id,
                detail={"content_hash": version.content_hash},
            )
        )
        await self.db.commit()
        return self._out(skill, version)

    async def read_reference(
        self,
        skill_id_or_name: str,
        path: str,
        actor: UserContext | None = None,
        *,
        version_number: int | None = None,
    ) -> tuple[Skill, SkillVersion, bytes]:
        skill = await self._get_accessible(skill_id_or_name, actor)
        if version_number is None:
            version = await self.repo.active_version(skill)
        else:
            version = await self.repo.version_by_number(skill.id, int(version_number))
        if version is None:
            raise NotFoundError(f"Skill {skill.name} has no active version")
        if not version.package_path:
            raise ValidationError(f"Skill {skill.name} has no package on disk")
        return skill, version, self.store.read_reference(version.package_path, path)

    # ------------------------------------------------------------------ enable

    async def set_display_name(
        self, skill_id: str, display_name: str, actor: UserContext
    ) -> SkillOut:
        """Set the human-facing label; blank/whitespace restores the internal name."""

        self._require(actor, "skills:write")
        skill = await self._get_accessible(skill_id, actor)
        self._authorize_scope(skill.scope_id, actor)
        value = (display_name or "").strip()
        if len(value) > SKILL_DISPLAY_NAME_MAX_LENGTH:
            raise ValidationError(
                f"Skill display name must be at most {SKILL_DISPLAY_NAME_MAX_LENGTH} characters"
            )
        skill.display_name = value
        await self.db.commit()
        latest = await self.repo.active_version(skill)
        return self._out(skill, latest)

    async def set_enabled(
        self, skill_id: str, enabled: bool, actor: UserContext
    ) -> SkillOut:
        self._require(actor, "skills:write")
        skill = await self._get_accessible(skill_id, actor)
        self._authorize_scope(skill.scope_id, actor)
        if enabled:
            await self._ensure_tools_available(skill, actor)
        skill.enabled = enabled
        if enabled:
            skill.review_status = "approved"
        await self.db.commit()
        latest = await self.repo.active_version(skill)
        return self._out(skill, latest)

    # ----------------------------------------------------------------- bindings

    async def bind(
        self,
        agent_id_or_name: str,
        skill_id_or_name: str,
        actor: UserContext,
        *,
        version: int | str | None = None,
        enabled: bool = True,
        commit: bool = True,
    ) -> AgentSkillBinding:
        self._require(actor, "skills:write")
        skill = await self._get_accessible(skill_id_or_name, actor)
        self._authorize_scope(skill.scope_id, actor)
        agent = await self._get_agent(agent_id_or_name)
        version_row: SkillVersion | None = None
        if version is not None:
            if isinstance(version, int) or str(version).isdigit():
                version_row = await self.repo.version_by_number(skill.id, int(version))
                if version_row is None:
                    raise NotFoundError(f"Skill version {version} not found")
            else:
                version_row = await self.repo.version_by_id(str(version))
                if version_row is None or version_row.skill_id != skill.id:
                    raise NotFoundError(f"Skill version {version} not found")
        else:
            version_row = await self.repo.active_version(skill)
        binding = await self.repo.get_binding(agent.id, skill.id)
        if binding is None:
            binding = AgentSkillBinding(
                agent_id=agent.id,
                skill_id=skill.id,
                version_id=version_row.id if version_row else None,
                enabled=enabled,
                bound_by=actor.user_id,
            )
            self.db.add(binding)
        else:
            binding.version_id = version_row.id if version_row else None
            binding.enabled = enabled
            binding.bound_by = actor.user_id
        config = dict(agent.draft_config or {})
        names = list(config.get("skill_names") or [])
        if enabled and skill.name not in names:
            names.append(skill.name)
        if not enabled:
            names = [name for name in names if name != skill.name]
        config["skill_names"] = names
        agent.draft_config = config
        self._event(
            skill,
            action="bind" if enabled else "unbind",
            actor=actor,
            version=version_row.version if version_row else None,
            detail={"agent_id": agent.id},
        )
        if commit:
            await self.db.commit()
            await self.db.refresh(binding)
        return binding

    async def unbind(
        self, agent_id_or_name: str, skill_id_or_name: str, actor: UserContext
    ) -> None:
        self._require(actor, "skills:write")
        skill = await self._get_accessible(skill_id_or_name, actor)
        self._authorize_scope(skill.scope_id, actor)
        agent = await self._get_agent(agent_id_or_name)
        binding = await self.repo.get_binding(agent.id, skill.id)
        if binding is None:
            raise NotFoundError("Skill is not bound to this Agent")
        await self.db.delete(binding)
        config = dict(agent.draft_config or {})
        config["skill_names"] = [
            name for name in (config.get("skill_names") or []) if name != skill.name
        ]
        agent.draft_config = config
        self._event(skill, action="unbind", actor=actor, detail={"agent_id": agent.id})
        await self.db.commit()

    async def list_bindings(
        self, agent_id_or_name: str, actor: UserContext | None = None
    ) -> list[dict[str, Any]]:
        agent = await self._get_agent(agent_id_or_name)
        bindings = await self.repo.bindings_for_agent(agent.id)
        result = []
        for binding in bindings:
            skill = await self.repo.get(binding.skill_id)
            if skill is None or (actor is not None and not self._can_access(skill, actor)):
                continue
            result.append(await self._binding_dict(binding, skill))
        return result

    async def list_bindings_for_skill(
        self, skill_id: str, actor: UserContext | None = None
    ) -> list[dict[str, Any]]:
        skill = await self._get_accessible(skill_id, actor)
        result = []
        for binding in await self.repo.bindings_for_skill(skill.id):
            result.append(await self._binding_dict(binding, skill))
        return result

    async def binding_out(self, binding: AgentSkillBinding) -> dict[str, Any]:
        skill = await self.repo.get(binding.skill_id)
        if skill is None:
            raise NotFoundError("Skill not found")
        return await self._binding_dict(binding, skill)

    async def _binding_dict(
        self, binding: AgentSkillBinding, skill: Skill
    ) -> dict[str, Any]:
        version = (
            await self.repo.version_by_id(binding.version_id)
            if binding.version_id
            else await self.repo.active_version(skill)
        )
        return {
            "id": binding.id,
            "agent_id": binding.agent_id,
            "skill_id": binding.skill_id,
            "skill_name": skill.name,
            "version_id": binding.version_id,
            "version": version.version if version else None,
            "declared_version": _declared_version(version),
            "enabled": binding.enabled and skill.enabled,
            "bound_by": binding.bound_by,
            "created_at": binding.created_at,
        }

    async def sync_agent_bindings(
        self, agent_id: str, contexts: Sequence[SkillContext], actor: UserContext
    ) -> None:
        """Replace an Agent's bindings at publish time (never called on draft save)."""

        existing = {binding.skill_id: binding for binding in await self.repo.bindings_for_agent(agent_id)}
        desired: dict[str, SkillContext] = {
            context.skill_id: context for context in contexts if context.skill_id
        }
        for skill_id, binding in existing.items():
            if skill_id not in desired:
                await self.db.delete(binding)
        for skill_id, context in desired.items():
            binding = existing.get(skill_id)
            version_id = context.version_id or None
            if binding is None:
                self.db.add(
                    AgentSkillBinding(
                        agent_id=agent_id,
                        skill_id=skill_id,
                        version_id=version_id,
                        enabled=True,
                        bound_by=actor.user_id,
                    )
                )
            else:
                binding.version_id = version_id
                binding.enabled = True
                binding.bound_by = actor.user_id
        await self.db.flush()

    async def uninstall(self, skill_id_or_name: str, actor: UserContext) -> None:
        self._require(actor, "skills:write")
        skill = await self._get_accessible(skill_id_or_name, actor)
        self._authorize_scope(skill.scope_id, actor)
        bindings = await self.repo.bindings_for_skill(skill.id)
        if bindings:
            raise ConflictError(
                "Skill is still bound to Agents; unbind it first: "
                + ", ".join(sorted(binding.agent_id for binding in bindings)),
                details={"agent_ids": [binding.agent_id for binding in bindings]},
            )
        versions = await self.repo.list_versions(skill.id)
        package_paths = [version.package_path for version in versions if version.package_path]
        self._event(
            skill, action="uninstall", actor=actor,
            detail={"versions": len(versions), "scope_id": skill.scope_id, "name": skill.name},
        )
        await self.db.delete(skill)
        await self.db.commit()
        for relative in package_paths:
            try:
                self.store.remove(relative)
            except Exception:  # noqa: BLE001 - DB is authoritative; log file cleanup issues
                logger.warning(
                    "skill package cleanup failed",
                    extra={"event": "skill_cleanup_failed", "path": relative},
                )

    # ---------------------------------------------------------------- resolve

    async def _candidates(
        self,
        actor: UserContext | None,
        *,
        agent_id: str | None = None,
    ) -> list[tuple[Skill, SkillVersion | None, AgentSkillBinding | None]]:
        bindings = await self.repo.bindings_for_agent(agent_id) if agent_id else []
        binding_by_skill = {binding.skill_id: binding for binding in bindings}
        if bindings:
            skills = list((await self.repo.get_many_by_ids(list(binding_by_skill))).values())
        else:
            skills = await self.repo.list_skills()
        candidates: list[tuple[Skill, SkillVersion | None, AgentSkillBinding | None]] = []
        for skill in skills:
            if actor is not None and not self._can_access(skill, actor):
                continue
            binding = binding_by_skill.get(skill.id)
            if binding is not None and not binding.enabled:
                continue
            if not skill.enabled:
                continue
            version = (
                await self.repo.version_by_id(binding.version_id)
                if binding is not None and binding.version_id
                else await self.repo.active_version(skill)
            )
            candidates.append((skill, version, binding))
        return candidates

    @staticmethod
    def _rank(
        candidates: list[tuple[Skill, SkillVersion | None, AgentSkillBinding | None]],
        query: str | None,
    ) -> list[tuple[float, Skill, SkillVersion | None]]:
        if not (query or "").strip():
            return [(0.0, skill, version) for skill, version, _ in candidates]
        terms = _terms(query or "")
        ranked: list[tuple[float, Skill, SkillVersion | None]] = []
        for skill, version, _ in candidates:
            tags = " ".join(_skill_tags(skill))
            score = 0.0
            for term in terms:
                if term in skill.name.casefold():
                    score += 3.0
                if term in skill.description.casefold():
                    score += 1.5
                if term in tags.casefold():
                    score += 1.0
            ranked.append((score, skill, version))
        ranked.sort(key=lambda item: (-item[0], item[1].name))
        matched = [item for item in ranked if item[0] > 0]
        return matched or ranked

    async def resolve_for_agent(
        self,
        skill_names: Sequence[str],
        user: UserContext,
        *,
        agent_id: str | None = None,
        pinned: dict[str, str] | None = None,
        query: str | None = None,
        max_skills: int | None = None,
        char_budget: int | None = None,
    ) -> list[SkillContext]:
        """Resolve bound skills, then load only the L2 candidates for this task."""

        requested = self._requested_names(skill_names)
        if not requested:
            return []
        settings = get_settings()
        pinned = pinned or {}
        bindings = await self.repo.bindings_for_agent(agent_id) if agent_id else []
        binding_by_skill = {binding.skill_id: binding for binding in bindings}
        if agent_id:
            # Runtime loading is always binding-authorized; a missing binding is
            # a hard failure, never a fallback to a global name lookup.
            by_id = await self.repo.get_many_by_ids(list(binding_by_skill))
            name_map = {skill.name: skill for skill in by_id.values()}
            missing = [name for name in requested if name not in name_map]
            if missing:
                raise ValidationError(
                    "Agent is not authorized for skills: " + ", ".join(missing),
                    details={"unbound_skills": missing},
                )
            skills = [name_map[name] for name in requested]
            bindings_for = [binding_by_skill[skill.id] for skill in skills]
        else:
            by_name = await self.repo.get_many_by_names(requested)
            self._ensure_available(requested, by_name)
            skills = [by_name[name] for name in requested]
            bindings_for = [None] * len(skills)

        missing_permissions: set[str] = set()
        candidates: list[tuple[Skill, SkillVersion | None, AgentSkillBinding | None]] = []
        for skill, binding in zip(skills, bindings_for, strict=True):
            if not self._can_access(skill, user):
                raise PermissionDeniedError(
                    f"Skill {skill.name} is outside your security scope",
                    details={"skill": skill.name, "scope_id": skill.scope_id},
                )
            if not skill.enabled or (binding is not None and not binding.enabled):
                raise ValidationError(
                    f"Disabled skill: {skill.name}",
                    details={"disabled_skills": [skill.name]},
                )
            version = await self._pinned_version(skill, pinned.get(skill.name), binding)
            requirements = self._requirements(skill, version)
            for code in requirements["required_permissions"]:
                if not user.has(code):
                    missing_permissions.add(code)
            candidates.append((skill, version, binding))
        if missing_permissions:
            raise PermissionDeniedError(
                "Missing required skill permissions: " + ", ".join(sorted(missing_permissions)),
                details={"missing_permissions": sorted(missing_permissions)},
            )

        ranked = self._rank(candidates, query)
        has_query = bool((query or "").strip())
        limit = max_skills or (settings.skill_max_loaded if has_query else len(ranked))
        selected = ranked[: max(0, limit)]
        budget = char_budget or (settings.skill_context_char_budget if has_query else 0)

        loaded: list[SkillContext] = []
        used_chars = 0
        for _score, skill, version in selected:  # noqa: B007 - score kept for readability
            instructions = version.content if version else ""
            if budget and used_chars + len(instructions) > budget and loaded:
                logger.info(
                    "skill skipped by context budget",
                    extra={
                        "event": "skill_skipped_budget",
                        "skill": skill.name,
                        "chars": len(instructions),
                        "budget": budget,
                    },
                )
                continue
            context = self._context(skill, version)
            context.description = skill.description
            context.tags = _skill_tags(skill)
            context.estimated_tokens = max(1, len(instructions) // TOKEN_CHARS_PER_TOKEN)
            context.reference_files = (
                self.store.reference_files(version.package_path)
                if version is not None and version.package_path
                else []
            )
            loaded.append(context)
            used_chars += len(instructions)
            if budget and used_chars >= budget:
                break
        return loaded

    async def validate_bindings(
        self,
        skill_names: Sequence[str],
        actor: UserContext,
        bound_tools: Sequence[str] = (),
        *,
        pinned: dict[str, str] | None = None,
    ) -> list[SkillContext]:
        """Validate skill dependencies against an explicitly supplied tool set."""
        contexts = await self.resolve_publish_skills(skill_names, actor, pinned=pinned)
        bound = set(bound_tools or ())
        missing_tools = {}
        for context in contexts:
            absent = sorted(set(context.required_tools) - bound)
            if absent:
                missing_tools[context.name] = absent
        if missing_tools:
            raise SkillDependencyError(
                "Skill required tools must be bound to the Agent: "
                + ", ".join(f"{name} ({', '.join(tools)})" for name, tools in missing_tools.items()),
                details={"missing_tools": missing_tools},
            )
        return contexts

    async def resolve_publish_skills(
        self,
        skill_names: Sequence[str],
        actor: UserContext,
        *,
        pinned: dict[str, str] | None = None,
    ) -> list[SkillContext]:
        """Resolve visible, enabled versions and the dependencies to authorize for publication."""

        requested = self._requested_names(skill_names)
        if not requested:
            return []
        by_name = await self.repo.get_many_by_names(requested)
        self._ensure_available(requested, by_name)
        missing_permissions: set[str] = set()
        contexts: list[SkillContext] = []
        for name in requested:
            skill = by_name[name]
            if not self._can_access(skill, actor):
                raise PermissionDeniedError(
                    f"Skill {name} is outside your security scope",
                    details={"skill": name, "scope_id": skill.scope_id},
                )
            version = await self._pinned_version(skill, (pinned or {}).get(name), None)
            requirements = self._requirements(skill, version)
            missing_permissions.update(requirements["required_permissions"])
            context = self._context(skill, version)
            context.required_tools = requirements["required_tools"]
            context.required_permissions = requirements["required_permissions"]
            context.tags = _skill_tags(skill)
            if version is not None and version.package_path:
                context.reference_files = self.store.reference_files(version.package_path)
            contexts.append(context)
        if missing_permissions:
            known = {
                permission.code
                for permission in await PermissionService(self.db).repo.permissions_by_codes(
                    sorted(missing_permissions)
                )
            }
            unknown = sorted(missing_permissions - known)
            if unknown:
                raise SkillDependencyError(
                    "Unknown skill permissions: " + ", ".join(unknown),
                    details={"unknown_permissions": unknown},
                )
        return contexts

    # ---------------------------------------------------------------- helpers

    @staticmethod
    def _requested_names(skill_names: Sequence[str]) -> list[str]:
        return [name.strip() for name in dict.fromkeys(skill_names or ()) if name and name.strip()]

    @staticmethod
    def _ensure_available(requested: Sequence[str], skills: dict[str, Skill]) -> None:
        missing = [name for name in requested if name not in skills]
        if missing:
            raise ValidationError(
                "Unknown skills: " + ", ".join(missing),
                details={"missing_skills": missing},
            )
        disabled = [name for name in requested if not skills[name].enabled]
        if disabled:
            raise ValidationError(
                "Disabled skills: " + ", ".join(disabled),
                details={"disabled_skills": disabled},
            )

    async def _pinned_version(
        self,
        skill: Skill,
        version_id: str | None,
        binding: AgentSkillBinding | None,
    ) -> SkillVersion | None:
        candidate_id = version_id or (binding.version_id if binding is not None else None)
        if candidate_id:
            version = await self.repo.version_by_id(candidate_id)
            if version is None:
                raise ValidationError(
                    f"Pinned skill version is missing for {skill.name}",
                    details={"missing_version": candidate_id},
                )
            if version.skill_id != skill.id:
                raise ValidationError(f"Pinned version does not belong to {skill.name}")
            return version
        return await self.repo.active_version(skill)

    @staticmethod
    def _requirements(skill: Skill, version: SkillVersion | None) -> dict[str, list[str]]:
        snapshot = (version.snapshot if version is not None else {}) or {}
        return {
            "required_tools": list(snapshot.get("required_tools") or skill.required_tools or []),
            "required_permissions": list(
                snapshot.get("required_permissions") or skill.required_permissions or []
            ),
        }

    async def _ensure_tools_available(self, skill: Skill, actor: UserContext) -> None:
        required = list(skill.required_tools or [])
        if not required:
            return
        from app.modules.tool.service import ToolService

        await ToolService(self.db).describe(required, actor)

    def _update_source(self, skill: Skill) -> str:
        ref = skill.source_ref or skill.source_path
        if skill.source == "builtin":
            root = default_builtin_dir()
            matches = [
                package
                for package in self.installer.discover(root)
                if package.name == skill.name or package.name == Path(skill.source_path).parent.name
            ]
            if not matches:
                raise ValidationError(f"Builtin source for skill {skill.name} is missing")
            return str(matches[0])
        if ref.startswith("local:"):
            return ref.removeprefix("local:")
        if ref.startswith("http://") or ref.startswith("https://"):
            return ref.split("#sha256:", 1)[0]
        if ref.startswith("builtin:"):
            return str(default_builtin_dir() / ref.removeprefix("builtin:"))
        if Path(ref).exists():
            return ref
        raise ValidationError(f"Skill {skill.name} has no updateable source: {ref!r}")

    async def _get_accessible(
        self, skill_id_or_name: str, actor: UserContext | None
    ) -> Skill:
        skill = await self.repo.get(skill_id_or_name) if len(skill_id_or_name) == 36 else None
        if skill is not None:
            if actor is not None and not self._can_access(skill, actor):
                raise NotFoundError(f"Skill {skill_id_or_name} not found")
            return skill
        rows = [
            row
            for row in await self.repo.list_by_name(skill_id_or_name)
            if actor is None or self._can_access(row, actor)
        ]
        if not rows:
            raise NotFoundError(f"Skill {skill_id_or_name} not found")
        public = next((row for row in rows if row.scope_id == "public"), None)
        return public or rows[0]

    @staticmethod
    def _scope_allows(scope_id: str, actor: UserContext) -> bool:
        if scope_id == "public":
            return True
        owner = _scope_owner(scope_id)
        if owner is None:
            # Named shared domains (e.g. an extension scope) are readable by
            # every authenticated caller; write access is stricter below.
            return True
        kind, value = owner
        if actor.is_superuser:
            return True
        if kind == "private":
            return actor.user_id == value
        return actor.tenant_id == value

    def _can_access(self, skill: Skill, actor: UserContext) -> bool:
        return self._scope_allows(skill.scope_id, actor)

    def _require(self, actor: UserContext, permission: str) -> None:
        if not actor.has(permission):
            raise PermissionDeniedError(f"Missing permission: {permission}")

    def _authorize_scope(self, scope_id: str, actor: UserContext) -> None:
        if not actor.has("skills:write"):
            raise PermissionDeniedError("Missing permission: skills:write")
        owner = _scope_owner(scope_id)
        if owner is None:
            if scope_id != "public" and not actor.is_superuser:
                raise PermissionDeniedError(
                    f"Only a superuser can manage the shared scope {scope_id}",
                    details={"scope_id": scope_id},
                )
            return
        if not self._scope_allows(scope_id, actor):
            raise PermissionDeniedError(
                f"Cannot manage skills in scope {scope_id}",
                details={"scope_id": scope_id},
            )

    async def _get_agent(self, agent_id_or_name: str):  # noqa: ANN202 - ORM return
        from app.modules.agent.models import Agent

        agent = await self.db.get(Agent, agent_id_or_name)
        if agent is None:
            agent = await self.db.scalar(select(Agent).where(Agent.name == agent_id_or_name))
        if agent is None:
            raise NotFoundError(f"Agent {agent_id_or_name} not found")
        return agent

    def _event(
        self,
        skill: Skill,
        *,
        action: str,
        actor: UserContext,
        version: int | None = None,
        detail: dict[str, Any] | None = None,
    ) -> None:
        self.db.add(
            SkillInstallEvent(
                skill_id=skill.id,
                version=version,
                action=action,
                status="ok",
                source_ref=skill.source_ref,
                actor_id=actor.user_id,
                detail=detail or {},
            )
        )

    # ----------------------------------------------------------------- outputs

    @staticmethod
    def _out(skill: Skill, latest: SkillVersion | None) -> SkillOut:
        return SkillOut(
            id=skill.id,
            name=skill.name,
            display_name=skill.display_name or skill.name,
            description=skill.description,
            version=_declared_version(latest, skill.current_version or 1),
            current_version=skill.current_version,
            enabled=skill.enabled,
            source=skill.source,
            scope_id=skill.scope_id,
            content_hash=skill.content_hash,
            source_path=skill.source_path,
            source_ref=skill.source_ref,
            package_path=skill.package_path,
            status=skill.status,
            review_status=skill.review_status,
            source_meta=dict(skill.source_meta or {}),
            version_id=latest.id if latest is not None else "",
            required_tools=list(skill.required_tools or []),
            required_permissions=list(skill.required_permissions or []),
            inputs=list(skill.inputs or []),
            outputs=list(skill.outputs or []),
            metadata=dict(skill.metadata_json or {}),
            created_at=skill.created_at,
            updated_at=skill.updated_at,
        )

    @classmethod
    def _detail_out(
        cls,
        skill: Skill,
        latest: SkillVersion | None,
        dependencies: Sequence[SkillDependency],
        *,
        files: Sequence[str] = (),
        references: Sequence[str] = (),
    ) -> SkillDetailOut:
        base = cls._out(skill, latest)
        return SkillDetailOut(
            **base.model_dump(),
            instructions=latest.content if latest else "",
            dependencies=[
                SkillDependencyOut.model_validate(dependency) for dependency in dependencies
            ],
            files=list(files),
            references=list(references),
        )

    @staticmethod
    def _context(skill: Skill, latest: SkillVersion | None) -> SkillContext:
        return SkillContext(
            name=skill.name,
            version=_declared_version(latest, skill.current_version or 1),
            instructions=latest.content if latest else "",
            required_tools=list(skill.required_tools or []),
            required_permissions=list(skill.required_permissions or []),
            skill_id=skill.id,
            version_id=latest.id if latest is not None else "",
            description=skill.description,
            scope_id=skill.scope_id,
        )
