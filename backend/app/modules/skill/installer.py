"""Unified skill installation service.

All frontends, APIs, CLIs and extensions register skills through this module.
Packages are staged, validated (structure, size, symlinks), hashed, and then
published as immutable version directories. Nothing in a package is executed.
"""

from __future__ import annotations

import os
import shutil
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.contracts import UserContext
from app.core.logging import get_logger
from app.modules.skill.exceptions import SkillDefinitionError
from app.modules.skill.loader import SKILL_FILENAME, SkillDefinition, load_skill
from app.modules.skill.models import (
    AgentSkillBinding,
    Skill,
    SkillDependency,
    SkillInstallEvent,
    SkillVersion,
)
from app.modules.skill.repository import SkillRepository
from app.modules.skill.store import (
    IGNORED_DIRS,
    SkillStore,
    extract_archive,
    hash_files,
    package_has_skill,
    read_package_files,
    strip_single_root,
    validate_relative_path,
)

logger = get_logger(__name__)

ARCHIVE_SUFFIXES = (".tar.gz", ".tgz", ".zip")


@dataclass
class FetchedSource:
    root: Path
    source_ref: str
    cleanup: Path | None = None


@dataclass
class PackagePreview:
    name: str
    declared_version: str
    description: str
    content_hash: str
    files: int
    origin: str
    conflict: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class InstallResult:
    skill: Skill
    version: SkillVersion | None
    created: bool = False
    changed: bool = False
    files: int = 0
    content_hash: str = ""


class SkillInstaller:
    def __init__(self, db: AsyncSession, *, store: SkillStore | None = None) -> None:
        self.db = db
        self.repo = SkillRepository(db)
        self.store = store or SkillStore()

    # --------------------------------------------------------------- public API

    async def preview(
        self,
        source: str,
        *,
        actor: UserContext,
        select: list[str] | None = None,
        scope_id: str = "public",
    ) -> list[PackagePreview]:
        _ = actor
        fetched = await self.fetch(source)
        try:
            packages = self.discover(fetched.root, select=select)
            previews: list[PackagePreview] = []
            seen: set[tuple[str, str]] = set()
            for package in packages:
                definition, files, content_hash = self._load_package(package)
                origin = self._origin(fetched.root, package / SKILL_FILENAME)
                existing = await self.repo.get_by_scope_name(scope_id, definition.name)
                conflict = ""
                if existing is not None:
                    latest = await self.repo.active_version(existing)
                    conflict = (
                        "unchanged"
                        if latest is not None and latest.content_hash == content_hash
                        else f"update (active v{existing.current_version})"
                    )
                if definition.name in {item.name for item in previews}:
                    raise SkillDefinitionError(
                        f"Duplicate skill name in source: {definition.name!r}"
                    )
                seen.add((scope_id, definition.name))
                previews.append(
                    PackagePreview(
                        name=definition.name,
                        declared_version=definition.version,
                        description=definition.description,
                        content_hash=content_hash,
                        files=len(files),
                        origin=origin,
                        conflict=conflict,
                        metadata=definition.metadata,
                    )
                )
            return previews
        finally:
            self._cleanup(fetched)

    async def install(
        self,
        source: str,
        *,
        actor: UserContext,
        scope_id: str = "public",
        enable: bool | None = None,
        select: list[str] | None = None,
        source_kind: str | None = None,
        metadata_overrides: dict[str, Any] | None = None,
        source_meta: dict[str, Any] | None = None,
        source_meta_by_name: dict[str, dict[str, Any]] | None = None,
        review_status: str = "approved",
    ) -> list[InstallResult]:
        fetched = await self.fetch(source)
        written: list[str] = []
        try:
            packages = self.discover(fetched.root, select=select)
            loaded: list[tuple[Path, SkillDefinition, list[tuple[str, bytes]], str, str]] = []
            names: set[str] = set()
            for package in packages:
                definition, files, content_hash = self._load_package(package)
                if definition.name in names:
                    raise SkillDefinitionError(
                        f"Duplicate skill name in source: {definition.name!r}"
                    )
                names.add(definition.name)
                loaded.append(
                    (
                        package,
                        definition,
                        files,
                        content_hash,
                        self._origin(fetched.root, package / SKILL_FILENAME),
                    )
                )
            results = []
            for _package, definition, files, content_hash, origin in loaded:
                result = await self._register(
                    definition=definition,
                    files=files,
                    content_hash=content_hash,
                    origin=origin,
                    source=source_kind or ("builtin" if scope_id == "public" else "imported"),
                    scope_id=scope_id,
                    source_ref=fetched.source_ref,
                    actor=actor,
                    enable=enable,
                    metadata_overrides=metadata_overrides,
                    source_meta=(
                        (source_meta_by_name or {}).get(definition.name, source_meta)
                    ),
                    review_status=review_status,
                )
                if result.changed and result.version is not None:
                    written.append(result.version.package_path)
                results.append(result)
            await self.db.commit()
            return results
        except Exception:
            await self.db.rollback()
            for relative in written:
                self.store.remove(relative)
            raise
        finally:
            self._cleanup(fetched)

    async def install_directory(
        self,
        directory: Path,
        *,
        actor: UserContext,
        scope_id: str = "public",
        source_kind: str = "imported",
        enable: bool | None = None,
        select: list[str] | None = None,
        metadata_overrides: dict[str, Any] | None = None,
        source_meta: dict[str, Any] | None = None,
        source_meta_by_name: dict[str, dict[str, Any]] | None = None,
        review_status: str = "approved",
    ) -> list[InstallResult]:
        return await self.install(
            str(Path(directory)),
            actor=actor,
            scope_id=scope_id,
            enable=enable,
            select=select,
            source_kind=source_kind,
            metadata_overrides=metadata_overrides,
            source_meta=source_meta,
            source_meta_by_name=source_meta_by_name,
            review_status=review_status,
        )

    async def seed_builtin(
        self, *, actor: UserContext | None = None, restore_uninstalled: bool = False
    ) -> list[InstallResult]:
        """Install builtin_skills packages once; never overwrite published data."""

        from app.modules.skill.store import default_builtin_dir

        root = default_builtin_dir()
        if not root.is_dir():
            return []
        packages = self.discover(root)
        if not packages:
            return []
        results: list[InstallResult] = []
        system = actor or system_actor()
        removed_names = set()
        if not restore_uninstalled:
            removed_names.update(await self.db.scalars(
                select(SkillInstallEvent.detail["name"].as_string()).where(
                    SkillInstallEvent.action == "uninstall",
                    SkillInstallEvent.detail["scope_id"].as_string() == "public",
                )
            ))
        loaded = []
        for package in packages:
            definition, files, content_hash = self._load_package(package)
            loaded.append((package, definition, files, content_hash))
        try:
            for _package, definition, files, content_hash in loaded:
                existing = await self.repo.get_by_scope_name("public", definition.name)
                if existing is not None:
                    latest = await self.repo.latest_version(existing.id)
                    if latest is not None and latest.content_hash == content_hash:
                        results.append(InstallResult(existing, latest))
                    else:
                        logger.warning(
                            "builtin skill differs from installed version; not overwriting",
                            extra={"event": "skill_seed_skipped", "skill": definition.name},
                        )
                        results.append(InstallResult(existing, latest))
                    continue
                if definition.name in removed_names:
                    continue
                origin = self._origin(root, _package / SKILL_FILENAME)
                results.append(
                    await self._register(
                        definition=definition,
                        files=files,
                        content_hash=content_hash,
                        origin=origin,
                        source="builtin",
                        scope_id="public",
                        source_ref=f"builtin:{origin}",
                        actor=system,
                        enable=False,
                        metadata_overrides=None,
                        source_meta={
                            "source_type": "builtin",
                            "repository": "",
                            "ref": None,
                            "commit_sha": "",
                            "subpath": origin,
                        },
                        review_status="approved",
                    )
                )
            await self.db.commit()
            return results
        except Exception:
            await self.db.rollback()
            raise

    # ------------------------------------------------------------------- fetch

    async def fetch(self, source: str) -> FetchedSource:
        raw = (source or "").strip()
        if not raw:
            raise SkillDefinitionError("Skill source is required")
        if raw.startswith("http://") or raw.startswith("https://"):
            return await self._fetch_url(raw)
        return self._fetch_local(Path(raw))

    def _fetch_local(self, source: Path) -> FetchedSource:
        settings = get_settings()
        if not settings.skill_allow_local_install:
            raise SkillDefinitionError("Local skill installation is disabled")
        source = source.expanduser().resolve()
        if not source.exists():
            raise SkillDefinitionError(f"Skill source does not exist: {source}")
        staging = self.store.staging_path()
        target = staging / "source"
        try:
            if source.is_dir():
                files = read_package_files(source)
                self._write_files(target, files)
            elif source.suffix in ARCHIVE_SUFFIXES:
                extract_archive(source.read_bytes(), source.name, target)
            else:
                raise SkillDefinitionError(
                    "Skill source must be a directory or a .zip/.tar.gz archive"
                )
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        return FetchedSource(target, f"local:{source}", cleanup=staging)

    async def _fetch_url(self, url: str) -> FetchedSource:
        settings = get_settings()
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme not in {"https"}:
            raise SkillDefinitionError("Only https skill sources are accepted")
        host = (parsed.hostname or "").lower()
        allowed = {item.lower() for item in settings.skill_allowed_source_hosts}
        if host not in allowed:
            raise SkillDefinitionError(
                f"Skill source host {host!r} is not allowlisted "
                f"({', '.join(sorted(allowed))})"
            )
        from app.modules.skill.sources import assert_public_host

        assert_public_host(host)
        download_url, subpath = self._resolve_github(parsed)
        max_bytes = settings.skill_package_max_mb * 1024 * 1024
        staging = self.store.staging_path()
        target = staging / "source"
        archive = b""
        async with httpx.AsyncClient(
            timeout=settings.skill_download_timeout_seconds, follow_redirects=False
        ) as client:
            async with client.stream("GET", download_url) as response:
                if response.status_code != 200:
                    shutil.rmtree(staging, ignore_errors=True)
                    raise SkillDefinitionError(
                        f"Skill download failed ({response.status_code}) for {download_url}"
                    )
                chunks: list[bytes] = []
                size = 0
                async for chunk in response.aiter_bytes():
                    size += len(chunk)
                    if size > max_bytes:
                        shutil.rmtree(staging, ignore_errors=True)
                        raise SkillDefinitionError(
                            f"Skill download exceeds the {settings.skill_package_max_mb} MB limit"
                        )
                    chunks.append(chunk)
                archive = b"".join(chunks)
        try:
            name = Path(urllib.parse.urlparse(download_url).path).name or "source.tar.gz"
            extract_archive(archive, name, target)
            root = target
            if subpath:
                candidate = (target / validate_relative_path(subpath)).resolve()
                if target not in candidate.parents and candidate != target:
                    raise SkillDefinitionError("GitHub subpath escapes the downloaded archive")
                if not candidate.is_dir():
                    raise SkillDefinitionError(f"GitHub subpath not found: {subpath}")
                root = candidate
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        digest = hash_files([("archive", archive)])
        return FetchedSource(root, f"{url}#sha256:{digest}", cleanup=staging)

    @staticmethod
    def _resolve_github(parsed: urllib.parse.ParseResult) -> tuple[str, str]:
        host = (parsed.hostname or "").lower()
        parts = [part for part in parsed.path.split("/") if part]
        if host == "github.com":
            if len(parts) < 2:
                raise SkillDefinitionError("GitHub source must look like /<owner>/<repo>")
            owner, repo = parts[0], parts[1].removesuffix(".git")
            ref = "HEAD"
            subpath = ""
            if len(parts) >= 4 and parts[2] in {"tree", "blob"}:
                ref = parts[3]
                subpath = "/".join(parts[4:])
            return f"https://codeload.github.com/{owner}/{repo}/tar.gz/{ref}", subpath
        return parsed.geturl(), ""

    @staticmethod
    def _strip_archive_root(target: Path) -> Path:
        return strip_single_root(target)

    # --------------------------------------------------------------- discovery

    def discover(
        self, root: Path, *, select: list[str] | None = None, strip_root: bool = True
    ) -> list[Path]:
        root = Path(root).resolve()
        if strip_root:
            root = self._strip_archive_root(root)
        if not root.exists() or not root.is_dir():
            raise SkillDefinitionError(f"Skill source is not a directory: {root}")
        candidates: list[Path] = []
        if (root / SKILL_FILENAME).is_file():
            candidates = [root]
        else:
            for directory, dirnames, filenames in os.walk(root, followlinks=False):
                current = Path(directory)
                dirnames[:] = sorted(
                    name
                    for name in dirnames
                    if name not in IGNORED_DIRS and not name.startswith(".")
                )
                if SKILL_FILENAME in filenames:
                    candidates.append(current)
                    dirnames[:] = []
        if not candidates:
            raise SkillDefinitionError(f"No {SKILL_FILENAME} found under {root}")
        if select:
            wanted = {item.strip() for item in select if item.strip()}
            filtered = []
            for candidate in candidates:
                if candidate.name in wanted:
                    filtered.append(candidate)
                    continue
                definition = load_skill(candidate / SKILL_FILENAME, base=root)
                if definition.name in wanted:
                    filtered.append(candidate)
            candidates = filtered
            if not candidates:
                raise SkillDefinitionError("No skill matched the requested selection")
        return sorted(candidates, key=lambda path: path.as_posix())

    def _load_package(
        self, package: Path
    ) -> tuple[SkillDefinition, list[tuple[str, bytes]], str]:
        definition = load_skill(package / SKILL_FILENAME, base=package)
        files = read_package_files(package)
        if not package_has_skill(files):
            raise SkillDefinitionError(f"Skill package is missing {SKILL_FILENAME}: {package}")
        content_hash = hash_files(files)
        return definition, files, content_hash

    @staticmethod
    def _origin(root: Path, skill_file: Path) -> str:
        try:
            return skill_file.resolve().relative_to(Path(root).resolve()).as_posix()
        except ValueError:
            return skill_file.as_posix()

    def _write_files(self, target: Path, files: list[tuple[str, bytes]]) -> None:
        target.mkdir(parents=True, exist_ok=True)
        for relative, data in files:
            destination = target / validate_relative_path(relative)
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(data)

    def _cleanup(self, fetched: FetchedSource) -> None:
        if fetched.cleanup is not None:
            shutil.rmtree(fetched.cleanup, ignore_errors=True)

    # -------------------------------------------------------------- registration

    async def _register(
        self,
        *,
        definition: SkillDefinition,
        files: list[tuple[str, bytes]],
        content_hash: str,
        origin: str,
        source: str,
        scope_id: str,
        source_ref: str,
        actor: UserContext,
        enable: bool | None,
        metadata_overrides: dict[str, Any] | None,
        source_meta: dict[str, Any] | None = None,
        review_status: str = "approved",
    ) -> InstallResult:
        existing = await self.repo.get_by_scope_name(scope_id, definition.name)
        metadata = dict(definition.metadata)
        if metadata_overrides:
            metadata.update(metadata_overrides)
        if existing is None:
            skill = Skill(
                name=definition.name,
                description=definition.description,
                current_version=0,
                enabled=False,
                source=source,
                scope_id=scope_id,
                content_hash=content_hash,
                source_path=origin,
                source_ref=source_ref,
                package_path="",
                status="installed",
                review_status=review_status,
                source_meta=dict(source_meta or {}),
                required_tools=list(definition.required_tools),
                required_permissions=list(definition.required_permissions),
                inputs=list(definition.inputs),
                outputs=list(definition.outputs),
                metadata_json=metadata,
            )
            self.db.add(skill)
            await self.db.flush()
            created = True
        else:
            skill = existing
            if scope_id != "public" and skill.metadata_json.get("owner_id") not in {
                None,
                actor.user_id,
            }:
                raise SkillDefinitionError(
                    f"Skill {definition.name!r} is owned by another scope"
                )
            created = False
            existing_version = await self.repo.version_by_hash(skill.id, content_hash)
            if existing_version is not None:
                reactivated = skill.current_version != existing_version.version
                if reactivated:
                    snapshot = existing_version.snapshot or {}
                    skill.current_version = existing_version.version
                    skill.package_path = existing_version.package_path
                    skill.content_hash = existing_version.content_hash
                    skill.source_ref = existing_version.source_ref
                    skill.description = str(snapshot.get("description") or skill.description)
                    skill.required_tools = list(snapshot.get("required_tools") or [])
                    skill.required_permissions = list(
                        snapshot.get("required_permissions") or []
                    )
                    skill.inputs = list(snapshot.get("inputs") or [])
                    skill.outputs = list(snapshot.get("outputs") or [])
                    skill.metadata_json = dict(snapshot.get("metadata") or {})
                    self.db.add(
                        SkillInstallEvent(
                            skill_id=skill.id,
                            version=existing_version.version,
                            action="activate",
                            status="ok",
                            source_ref=existing_version.source_ref,
                            actor_id=actor.user_id,
                            detail={"content_hash": content_hash},
                        )
                    )
                if enable is True and not skill.enabled:
                    skill.enabled = True
                return InstallResult(
                    skill=skill,
                    version=existing_version,
                    created=False,
                    changed=reactivated,
                    files=len(files),
                    content_hash=content_hash,
                )
        max_version = await self.repo.max_version(skill.id)
        version_number = max_version + 1
        relative = self.store.package_relative(source, scope_id, skill.id, version_number)
        stored = self.store.write_package(files, relative)
        if stored.content_hash != content_hash:
            raise SkillDefinitionError(
                f"Published package hash mismatch for {definition.name!r}: "
                f"{stored.content_hash} != {content_hash}"
            )
        version = SkillVersion(
            skill_id=skill.id,
            version=version_number,
            content=definition.instructions,
            snapshot=definition.snapshot(),
            content_hash=content_hash,
            package_path=relative,
            source_ref=source_ref,
            status="installed",
            created_by=actor.user_id,
        )
        self.repo.add_version(version)
        skill.description = definition.description
        skill.current_version = version_number
        skill.source = source
        skill.scope_id = scope_id
        skill.content_hash = content_hash
        skill.source_path = origin
        skill.source_ref = source_ref
        skill.package_path = relative
        skill.status = "installed"
        skill.review_status = review_status
        if source_meta is not None:
            skill.source_meta = dict(source_meta)
        skill.required_tools = list(definition.required_tools)
        skill.required_permissions = list(definition.required_permissions)
        skill.inputs = list(definition.inputs)
        skill.outputs = list(definition.outputs)
        skill.metadata_json = metadata
        if enable is not None:
            skill.enabled = enable
        await self.db.flush()
        await self._sync_dependencies(skill, definition)
        self.db.add(
            SkillInstallEvent(
                skill_id=skill.id,
                version=version_number,
                action="install" if created else "update",
                status="ok",
                source_ref=source_ref,
                actor_id=actor.user_id,
                detail={
                    "files": len(files),
                    "content_hash": content_hash,
                    "package_path": relative,
                    "origin": origin,
                },
            )
        )
        await self.db.flush()
        return InstallResult(
            skill=skill,
            version=version,
            created=created,
            changed=True,
            files=len(files),
            content_hash=content_hash,
        )

    async def _sync_dependencies(self, skill: Skill, definition: SkillDefinition) -> None:
        desired = {("tool", name) for name in definition.required_tools} | {
            ("permission", code) for code in definition.required_permissions
        }
        existing = await self.repo.list_dependencies(skill.id)
        present = {(row.kind, row.ref): row for row in existing}
        for key, row in present.items():
            if key not in desired:
                await self.db.delete(row)
        for kind, ref in sorted(desired):
            if (kind, ref) not in present:
                self.db.add(SkillDependency(skill_id=skill.id, kind=kind, ref=ref))


def system_actor() -> UserContext:
    return UserContext(
        user_id="system",
        username="system",
        display_name="System",
        is_superuser=True,
        roles=["admin"],
        permissions={"*"},
    )


def bind_agent_skill(
    agent_id: str,
    skill: Skill,
    version: SkillVersion | None,
    actor: UserContext,
    *,
    enabled: bool = True,
) -> AgentSkillBinding:
    return AgentSkillBinding(
        agent_id=agent_id,
        skill_id=skill.id,
        version_id=version.id if version is not None else None,
        enabled=enabled,
        bound_by=actor.user_id,
    )


def unique_binding(
    binding: AgentSkillBinding,
    *,
    version: SkillVersion | None,
    enabled: bool = True,
) -> AgentSkillBinding:
    binding.version_id = version.id if version is not None else None
    binding.enabled = enabled
    return binding


