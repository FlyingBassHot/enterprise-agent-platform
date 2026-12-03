"""Asynchronous skill import jobs.

A job isolates fetch/scan work from the request and from Agent execution. The
formal skill directory is only written by the installer after the caller
confirms selected candidates whose preview hashes still match.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.contracts import UserContext
from app.core.exceptions import ConflictError, NotFoundError, ValidationError
from app.core.logging import get_logger
from app.infrastructure.database.session import get_session_factory
from app.modules.skill.installer import SkillInstaller
from app.modules.skill.loader import load_skill
from app.modules.skill.models import SkillImportJob
from app.modules.skill.repository import SkillRepository
from app.modules.skill.sources import (
    GitHubProvider,
    ResolvedSource,
    SourceSpec,
    candidate_tree,
    detect_risks,
)
from app.modules.skill.store import (
    SkillStore,
    extract_archive,
    hash_files,
    read_package_files,
    strip_single_root,
    validate_relative_path,
)

logger = get_logger(__name__)

ACTIVE_STATUSES = {"queued", "fetching", "scanning", "awaiting_confirmation", "installing"}
TASKS: dict[str, asyncio.Task] = {}


class SkillImportService:
    def __init__(
        self,
        db: AsyncSession,
        *,
        store: SkillStore | None = None,
        provider: GitHubProvider | None = None,
    ) -> None:
        self.db = db
        self.repo = SkillRepository(db)
        self.store = store or SkillStore()
        self.provider = provider or GitHubProvider(store=self.store)
        self.installer = SkillInstaller(db, store=self.store)

    # ---------------------------------------------------------------- creation

    async def create_github_job(self, spec: SourceSpec, actor: UserContext) -> SkillImportJob:
        await self.cleanup_stale()
        key = self._request_key(actor, spec.to_dict())
        existing = await self._active_job(actor.user_id, key)
        if existing is not None:
            return existing
        job = SkillImportJob(
            actor_id=actor.user_id,
            request_key=key,
            source_type="github",
            source_json=spec.to_dict(),
            status="queued",
            repository=spec.repository,
            ref=spec.ref,
            subpath=spec.subpath or "",
        )
        self.db.add(job)
        await self.db.commit()
        await self.db.refresh(job)
        self._schedule(job.id, self._run_github(job.id, spec))
        return job

    async def create_zip_job(
        self,
        data: bytes,
        filename: str,
        actor: UserContext,
        *,
        selected_skills: list[str] | tuple[str, ...] | None = None,
    ) -> SkillImportJob:
        await self.cleanup_stale()
        settings = get_settings()
        limit = settings.skill_package_max_mb * 1024 * 1024
        if len(data) > limit:
            raise ValidationError(f"ZIP upload exceeds the {settings.skill_package_max_mb} MB limit")
        digest = hashlib.sha256(data).hexdigest()
        spec = SourceSpec(
            source_type="zip",
            selected_skills=tuple(selected_skills or ()),
            origin=filename,
            filename=filename,
        )
        key = self._request_key(actor, {**spec.to_dict(), "sha256": digest})
        existing = await self._active_job(actor.user_id, key)
        if existing is not None:
            return existing
        job = SkillImportJob(
            actor_id=actor.user_id,
            request_key=key,
            source_type="zip",
            source_json={**spec.to_dict(), "sha256": digest},
            status="scanning",
            repository="",
        )
        self.db.add(job)
        await self.db.commit()
        await self.db.refresh(job)
        staging = self._job_staging_dir(job.id)
        (staging / "upload.zip").write_bytes(data)
        job.staging_path = str(staging)
        await self.db.commit()
        self._schedule(job.id, self._run_zip(job.id, staging / "upload.zip", spec))
        return job

    # ------------------------------------------------------------------- jobs

    async def get_job(self, job_id: str, actor: UserContext) -> SkillImportJob:
        job = await self.db.get(SkillImportJob, job_id)
        if job is None:
            raise NotFoundError(f"Import job {job_id} not found")
        # Background tasks commit in their own sessions; refresh identity-map
        # state before returning it to the caller.
        await self.db.refresh(job)
        if not actor.is_superuser and job.actor_id != actor.user_id:
            raise NotFoundError(f"Import job {job_id} not found")
        return job

    async def cancel_job(self, job_id: str, actor: UserContext) -> SkillImportJob:
        job = await self.get_job(job_id, actor)
        if job.status in {"completed", "failed", "cancelled"}:
            return job
        if job.status == "installing":
            raise ConflictError("Cannot cancel a job while it is installing")
        job.status = "cancelled"
        await self.db.commit()
        self._cleanup_staging(job)
        return job

    async def cleanup_stale(self) -> int:
        settings = get_settings()
        cutoff = datetime.now(UTC) - timedelta(seconds=settings.skill_job_ttl_seconds)
        rows = list(
            (
                await self.db.scalars(
                    select(SkillImportJob).where(
                        SkillImportJob.status.in_(
                            ["queued", "fetching", "scanning", "awaiting_confirmation"]
                        ),
                        SkillImportJob.created_at < cutoff,
                    )
                )
            ).all()
        )
        for job in rows:
            job.status = "cancelled"
            job.error = "expired before confirmation"
            self._cleanup_staging(job)
        if rows:
            await self.db.commit()
        return len(rows)

    async def _active_job(self, actor_id: str, request_key: str) -> SkillImportJob | None:
        return await self.db.scalar(
            select(SkillImportJob)
            .where(
                SkillImportJob.actor_id == actor_id,
                SkillImportJob.request_key == request_key,
                SkillImportJob.status.in_(list(ACTIVE_STATUSES)),
            )
            .order_by(SkillImportJob.created_at.desc())
            .limit(1)
        )

    # ------------------------------------------------------------ background

    def _schedule(self, job_id: str, coroutine) -> None:  # noqa: ANN001
        task = asyncio.create_task(coroutine)
        TASKS[job_id] = task
        task.add_done_callback(lambda _task: TASKS.pop(job_id, None))

    async def _run_github(self, job_id: str, spec: SourceSpec) -> None:
        async with get_session_factory()() as db:
            service = SkillImportService(db, store=self.store, provider=self.provider)
            job = await db.get(SkillImportJob, job_id)
            if job is None or job.status == "cancelled":
                return
            try:
                job.status = "fetching"
                await db.commit()
                resolved: ResolvedSource = await service.provider.resolve(spec)
                job.status = "scanning"
                job.commit_sha = resolved.commit_sha
                job.ref = resolved.ref
                job.subpath = resolved.subpath or ""
                await db.commit()
                staging = service._job_staging_dir(job.id)
                job.staging_path = str(staging)
                await db.commit()
                source_root = await service.provider.download(resolved, staging)
                await service._scan_job(job, source_root, spec)
            except Exception as exc:  # noqa: BLE001 - job failures are reported to the caller
                await service._fail(db, job, exc)

    async def _run_zip(self, job_id: str, archive: Path, spec: SourceSpec) -> None:
        async with get_session_factory()() as db:
            service = SkillImportService(db, store=self.store)
            job = await db.get(SkillImportJob, job_id)
            if job is None or job.status == "cancelled":
                return
            try:
                unpacked = archive.parent / "unpacked"
                unpacked.mkdir(parents=True, exist_ok=True)
                extract_archive(archive.read_bytes(), archive.name, unpacked)
                source_root = archive.parent / "source"
                os.replace(strip_single_root(unpacked), source_root)
                await service._scan_job(job, source_root, spec)
            except Exception as exc:  # noqa: BLE001
                await service._fail(db, job, exc)

    async def _fail(self, db: AsyncSession, job: SkillImportJob, exc: Exception) -> None:
        job.status = "failed"
        job.error = str(exc)
        await db.commit()
        self._cleanup_staging(job)
        logger.warning(
            "skill import job failed",
            extra={"event": "skill_import_failed", "job_id": job.id, "error": str(exc)},
        )

    def _job_staging_dir(self, job_id: str) -> Path:
        self.store.ensure_layout()
        staging = self.store.root / "staging" / "jobs" / job_id
        staging.mkdir(parents=True, exist_ok=True)
        return staging

    async def _scan_job(self, job: SkillImportJob, source_root: Path, spec: SourceSpec) -> None:
        if job.status == "cancelled":
            self._cleanup_staging(job)
            return
        job.status = "scanning"
        await self.db.commit()
        root = source_root
        prefix = Path()
        if job.subpath:
            candidate = (root / validate_relative_path(job.subpath)).resolve()
            if root not in candidate.parents and candidate != root:
                raise ValidationError("Resolved subpath escapes the repository root")
            if not candidate.is_dir():
                raise ValidationError(f"Resolved subpath not found: {job.subpath}")
            root = candidate
            prefix = Path(job.subpath)
        candidates = await self._scan(root, job, spec, prefix=prefix)
        job.candidates = candidates
        job.status = "awaiting_confirmation"
        await self.db.commit()

    async def _scan(
        self,
        root: Path,
        job: SkillImportJob,
        spec: SourceSpec,
        *,
        prefix: Path = Path(),
    ) -> list[dict[str, Any]]:
        packages = self.installer.discover(root, strip_root=False)
        candidates: list[dict[str, Any]] = []
        seen: set[str] = set()
        for package in packages:
            definition = load_skill(package / "SKILL.md", base=root)
            files = read_package_files(package)
            content_hash = hash_files(files)
            if definition.name in seen:
                raise ValidationError(
                    f"Duplicate skill name in source: {definition.name!r}"
                )
            seen.add(definition.name)
            relative = (prefix / package.relative_to(root)).as_posix()
            tree = candidate_tree(package)
            scripts = [path for path in tree if path.startswith("scripts/")]
            existing = await self.repo.get_by_scope_name("public", definition.name)
            conflict = None
            if existing is not None:
                same_content = existing.content_hash == content_hash
                existing_meta = existing.source_meta or {}
                if job.source_type == "zip":
                    same_source = (
                        existing_meta.get("source_type") == "zip"
                        and existing_meta.get("archive_sha256")
                        == (job.source_json or {}).get("sha256")
                    )
                else:
                    existing_repo = str(existing_meta.get("repository") or "")
                    same_source = existing_repo == job.repository
                conflict = {
                    "existing_skill_id": existing.id,
                    "existing_version": existing.current_version,
                    "same_content": same_content,
                    "same_source": same_source,
                    "requires_review": not same_content,
                    "message": (
                        "already installed with identical content"
                        if same_content
                        else (
                            "same name from the same source; installing creates a new version"
                            if same_source
                            else "same name from a different source; installation is blocked"
                        )
                    ),
                }
            risks = detect_risks(files, definition.instructions)
            risk_level = (
                "high"
                if any(item["level"] == "high" for item in risks)
                else "medium"
                if risks
                else "low"
            )
            candidates.append(
                {
                    "id": definition.name,
                    "name": definition.name,
                    "description": definition.description,
                    "declared_version": definition.version,
                    "relative_path": relative,
                    "content_hash": content_hash,
                    "files": tree,
                    "scripts": scripts,
                    "dependencies": {
                        "required_tools": list(definition.required_tools),
                        "required_permissions": list(definition.required_permissions),
                        "metadata": definition.metadata,
                    },
                    "risks": risks,
                    "risk_level": risk_level,
                    "conflict": conflict,
                }
            )
        selected = set(spec.selected_skills or ())
        if selected:
            candidates = [candidate for candidate in candidates if candidate["name"] in selected]
            missing = selected - {candidate["name"] for candidate in candidates}
            if missing:
                raise ValidationError(
                    "Requested skills were not found in the source: " + ", ".join(sorted(missing))
                )
        if not candidates:
            raise ValidationError("No matching skill candidates found")
        return candidates

    # ---------------------------------------------------------------- install

    async def install(
        self, job_id: str, candidate_ids: list[str], actor: UserContext
    ) -> dict[str, Any]:
        job = await self.get_job(job_id, actor)
        if job.status == "completed":
            return dict(job.result or {})
        if job.status != "awaiting_confirmation":
            raise ConflictError(f"Import job is {job.status}, not awaiting confirmation")
        selected_ids = list(dict.fromkeys(candidate_ids))
        if not selected_ids:
            raise ValidationError("Select at least one candidate to install")
        candidates = {candidate["id"]: candidate for candidate in job.candidates or []}
        missing = [candidate_id for candidate_id in selected_ids if candidate_id not in candidates]
        if missing:
            raise ValidationError("Unknown candidates: " + ", ".join(missing))
        for candidate_id in selected_ids:
            candidate = candidates[candidate_id]
            if candidate.get("conflict") and not candidate["conflict"].get("same_source", True):
                raise ConflictError(
                    f"Skill {candidate['name']} already exists from a different source; "
                    "uninstall or rename it before importing"
                )
        staging = Path(job.staging_path).resolve()
        root = staging / "source"
        if not root.is_dir():
            raise ValidationError("Import staging directory is missing; rescan the source")
        for candidate_id in selected_ids:
            package = (root / validate_relative_path(candidates[candidate_id]["relative_path"])).resolve()
            if root not in package.parents and package != root:
                raise ValidationError("Candidate path escapes the staging directory")
            files = read_package_files(package)
            if hash_files(files) != candidates[candidate_id]["content_hash"]:
                job.status = "failed"
                job.error = f"Preview hash changed for {candidate_id}; rescan before installing"
                await self.db.commit()
                self._cleanup_staging(job)
                raise ConflictError(job.error)
        job.status = "installing"
        await self.db.commit()
        base_meta = {
            "source_type": job.source_type,
            "repository": job.repository,
            "ref": job.ref,
            "commit_sha": job.commit_sha,
            "archive_sha256": (job.source_json or {}).get("sha256"),
            "filename": (job.source_json or {}).get("filename"),
        }
        source_meta_by_name = {
            candidate_id: {
                **base_meta,
                "subpath": candidates[candidate_id]["relative_path"],
                "content_hash": candidates[candidate_id]["content_hash"],
            }
            for candidate_id in selected_ids
        }
        try:
            results = await self.installer.install(
                str(root),
                actor=actor,
                scope_id="public",
                enable=False,
                select=selected_ids,
                source_kind="imported",
                source_meta=base_meta,
                source_meta_by_name=source_meta_by_name,
                review_status="pending",
            )
        except Exception as exc:
            job.status = "awaiting_confirmation"
            job.error = str(exc)
            await self.db.commit()
            raise
        installed = [
            {
                "id": result.skill.id,
                "name": result.skill.name,
                "version": result.version.version if result.version else None,
                "content_hash": result.content_hash,
            }
            for result in results
        ]
        job.status = "completed"
        job.error = ""
        job.result = {"installed": installed}
        await self.db.commit()
        self._cleanup_staging(job)
        return dict(job.result)

    # ---------------------------------------------------------------- helpers

    def _cleanup_staging(self, job: SkillImportJob) -> None:
        if not job.staging_path:
            return
        staging = Path(job.staging_path).resolve()
        allowed = (self.store.root / "staging").resolve()
        if staging == allowed or allowed not in staging.parents:
            return
        shutil.rmtree(staging, ignore_errors=True)

    @staticmethod
    def _request_key(actor: UserContext, payload: dict[str, Any]) -> str:
        canonical = json.dumps(
            {"actor": actor.user_id, **payload}, sort_keys=True, separators=(",", ":"), default=str
        )
        return hashlib.sha256(canonical.encode()).hexdigest()


def job_payload(job: SkillImportJob) -> dict[str, Any]:
    return {
        "id": job.id,
        "status": job.status,
        "source_type": job.source_type,
        "source": job.source_json or {},
        "repository": job.repository,
        "ref": job.ref,
        "commit_sha": job.commit_sha,
        "subpath": job.subpath,
        "candidates": job.candidates or [],
        "result": job.result or {},
        "error": job.error,
        "created_at": job.created_at,
        "updated_at": job.updated_at,
    }
