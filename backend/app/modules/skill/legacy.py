"""One-way, idempotent migration from legacy scan roots to the managed store.

Migration never deletes or moves legacy files: it copies/reconstructs immutable
package directories, then points existing DB rows at them. Historical versions
without package files are reconstructed from their stored snapshot/content so
an old version remains reproducible.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import tarfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.contracts import UserContext
from app.core.logging import get_logger
from app.modules.skill.loader import SKILL_FILENAME, SkillDefinition, load_skill
from app.modules.skill.models import AgentSkillBinding, Skill, SkillInstallEvent
from app.modules.skill.repository import SkillRepository
from app.modules.skill.store import (
    SkillStore,
    default_builtin_dir,
    legacy_scan_roots,
    read_package_files,
)

logger = get_logger(__name__)


class SkillMigration:
    def __init__(self, db: AsyncSession, *, store: SkillStore | None = None) -> None:
        self.db = db
        self.store = store or SkillStore()
        self.repo = SkillRepository(db)

    async def run(self, *, actor: UserContext, backup: bool = True) -> dict[str, Any]:
        legacy = self._discover_legacy()
        builtin = self._discover(default_builtin_dir())
        skills = await self.repo.list_skills()
        pending = [
            skill
            for skill in skills
            if not (
                skill.package_path
                and skill.content_hash
                and self.store.resolve(skill.package_path).is_dir()
            )
        ]
        backup_path = self.backup() if backup and pending else None
        migrated = 0
        skipped = 0
        for skill in skills:
            if (
                skill.package_path
                and skill.content_hash
                and self.store.resolve(skill.package_path).is_dir()
            ):
                skipped += 1
                continue
            package = legacy.get(skill.name) or builtin.get(skill.name)
            source, scope = self._classify(skill, builtin.get(skill.name) is not None)
            versions = await self.repo.list_versions(skill.id)
            if not versions:
                skipped += 1
                continue
            active_version = skill.current_version or max(row.version for row in versions)
            for version in versions:
                if version.package_path and self.store.resolve(version.package_path).is_dir():
                    continue
                relative = self.store.package_relative(
                    source, scope, skill.id, version.version
                )
                if package is not None and version.version == active_version:
                    files = read_package_files(package[1])
                    stored = self.store.write_package(files, relative)
                    origin = package[0].source_path
                else:
                    stored = self.store.write_generated_version(
                        relative,
                        version.snapshot or {"name": skill.name},
                        version.content,
                    )
                    origin = f"legacy-db:{skill.name}:v{version.version}"
                version.package_path = stored.relative_path
                version.content_hash = stored.content_hash
                version.source_ref = f"legacy:{origin}"
            active = next(
                (row for row in versions if row.version == active_version), versions[-1]
            )
            skill.source = source
            skill.scope_id = scope
            skill.package_path = active.package_path
            skill.content_hash = active.content_hash
            skill.source_ref = active.source_ref
            skill.source_path = active.source_ref.removeprefix("legacy:")
            if not skill.description:
                snapshot = active.snapshot or {}
                skill.description = str(snapshot.get("description") or "")
            self.db.add(
                SkillInstallEvent(
                    skill_id=skill.id,
                    version=active_version,
                    action="migrate",
                    status="ok",
                    source_ref=active.source_ref,
                    actor_id=actor.user_id,
                    detail={
                        "from": skill.source_path,
                        "versions": len(versions),
                        "package_path": active.package_path,
                    },
                )
            )
            migrated += 1
        bound = await self._migrate_bindings(actor)
        await self.db.commit()
        return {
            "migrated_skills": migrated,
            "skipped_skills": skipped,
            "bindings_created": bound,
            "backup": str(backup_path) if backup_path else None,
        }

    # ----------------------------------------------------------------- helpers

    def _classify(self, skill: Skill, is_builtin: bool) -> tuple[str, str]:
        if is_builtin or skill.source == "builtin":
            return "builtin", "public"
        metadata = skill.metadata_json or {}
        extension = metadata.get("extension")
        if isinstance(extension, str) and extension:
            return "imported", extension
        if skill.scope_id and skill.scope_id != "public":
            return skill.source or "imported", skill.scope_id
        return skill.source or "imported", "public"

    def _discover_legacy(self) -> dict[str, tuple[SkillDefinition, Path]]:
        found: dict[str, tuple[SkillDefinition, Path]] = {}
        for root in legacy_scan_roots():
            for name, item in self._discover(root).items():
                found.setdefault(name, item)
        return found

    @staticmethod
    def _discover(root: Path) -> dict[str, tuple[SkillDefinition, Path]]:
        if not root or not root.is_dir():
            return {}
        candidates: set[Path] = set()
        candidates.update(path for path in root.glob("**/skills/*/SKILL.md") if path.is_file())
        candidates.update(path for path in root.glob("*/SKILL.md") if path.is_file())
        if (root / SKILL_FILENAME).is_file():
            candidates.add(root / SKILL_FILENAME)
        definitions: dict[str, tuple[SkillDefinition, Path]] = {}
        for skill_file in sorted(candidates, key=lambda path: path.as_posix()):
            try:
                definition = load_skill(skill_file, base=root)
            except Exception as exc:  # noqa: BLE001 - one bad legacy package must not block the rest
                logger.warning(
                    "legacy skill skipped",
                    extra={"event": "skill_migrate_skip", "path": str(skill_file), "error": str(exc)},
                )
                continue
            definitions.setdefault(definition.name, (definition, skill_file.parent))
        return definitions

    async def _migrate_bindings(self, actor: UserContext) -> int:
        from app.modules.agent.models import Agent, AgentVersion

        created = 0
        agents = list((await self.db.scalars(select(Agent))).all())
        for agent in agents:
            names = list((agent.draft_config or {}).get("skill_names") or [])
            pins: dict[str, str] = {}
            if agent.current_version_id:
                version = await self.db.get(AgentVersion, agent.current_version_id)
                if version is not None:
                    snapshot = version.snapshot or {}
                    names.extend(snapshot.get("skill_names") or [])
                    pins = dict(snapshot.get("skill_versions") or {})
            for name in dict.fromkeys(item for item in names if item):
                skill = await self.repo.get_by_name(name)
                if skill is None:
                    continue
                binding = await self.repo.get_binding(agent.id, skill.id)
                if binding is not None:
                    continue
                version_id = pins.get(name)
                version = (
                    await self.repo.version_by_id(version_id)
                    if version_id
                    else await self.repo.active_version(skill)
                )
                self.db.add(
                    AgentSkillBinding(
                        agent_id=agent.id,
                        skill_id=skill.id,
                        version_id=version.id if version is not None else None,
                        enabled=True,
                        bound_by=actor.user_id,
                    )
                )
                created += 1
        await self.db.flush()
        return created

    # ---------------------------------------------------------------- backup

    def backup(self) -> Path:
        settings = get_settings()
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        base = Path(settings.storage_dir).expanduser().parent / "backups" / f"skills-migrate-{stamp}"
        base.mkdir(parents=True, exist_ok=True)
        if settings.is_sqlite:
            source_path = Path(settings.database_url.split("///")[-1]).expanduser()
            if source_path.exists():
                target = base / "platform.db"
                with sqlite3.connect(source_path) as source, sqlite3.connect(target) as dest:
                    source.backup(dest)
        if self.store.root.is_dir():
            archive_path = base / "skills.tar.gz"
            with tarfile.open(archive_path, "w:gz") as archive:
                archive.add(self.store.root, arcname="skills")
        manifest = {
            "created_at": stamp,
            "skill_root": str(self.store.root),
            "database": settings.database_url,
            "files": self._manifest(),
        }
        (base / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return base

    def _manifest(self) -> list[dict[str, Any]]:
        if not self.store.root.is_dir():
            return []
        entries: list[dict[str, Any]] = []
        for path in sorted(self.store.root.rglob("*")):
            if not path.is_file() or "staging" in path.parts:
                continue
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            entries.append(
                {
                    "path": path.relative_to(self.store.root).as_posix(),
                    "sha256": digest,
                    "size": path.stat().st_size,
                }
            )
        return entries
