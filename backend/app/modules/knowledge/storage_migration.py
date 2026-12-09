"""Owner-scoped migration of legacy knowledge originals and chat artifacts (§13).

Existing deployments still store blobs under global keys
(``knowledge/<document>/<version><suffix>`` and ``artifacts/<id><suffix>``).  The
target layout is per-user: ``users/<owner>/objects/...`` for knowledge originals
and ``users/<owner>/artifacts/...`` for chat attachments.  This module:

* prechecks legacy blobs read-only and reports owner, hash, size and target key;
* copies the bytes, verifies the copy by SHA-256 and size, then switches the
  database reference with compare-and-swap updates in a short transaction while
  keeping the legacy file and any pre-existing original rows untouched;
* records a validated rollback journal in storage before the first switch, so
  references can be reverted without deleting either copy;
* quarantines blobs whose owner is unknown, blocks content shared by several
  documents (the legacy delete path removes by key without reference counts)
  and reports any reference that changed between planning and switching
  without mutating the original record.

The persistent entry point is the ``storage_migrate`` job handler.  It requires
an active superuser (or the reserved empty system ``user_id``), accepts only the
``precheck``/``migrate``/``rollback`` modes and resolves rollback journals from
the tool's own ``system/storage_migration/<uuid>.json`` namespace; a payload can
never point the handler at an arbitrary storage key.

Handler registration belongs to the job-system bootstrap (w41b):

.. code-block:: python

    from app.modules.knowledge.storage_migration import (
        register_storage_migrate_handler,
    )

    register_storage_migrate_handler()

Enqueue a run with the regular job service::

    await JobService(db).enqueue(
        user_id=admin_id,
        job_type="storage_migrate",
        payload={"mode": "precheck"},
        idempotency_key="storage-migrate-2026-12",
    )

Payload keys: ``mode`` (``precheck`` | ``migrate`` | ``rollback``),
``kinds`` (``["knowledge", "artifacts"]`` subset), ``document_ids``,
``artifact_ids``, ``limit``, ``allow_shared`` and, for rollback, ``run_id`` (or
the tool-generated ``journal_key``).
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.ids import new_id
from app.infrastructure.storage.base import StorageBackend
from app.infrastructure.storage.paths import (
    artifact_key,
    object_key,
    owner_from_key,
    safe_owner,
    validate_key,
)
from app.modules.execution.models import Artifact
from app.modules.jobs.handlers import JobContext, JobError, register_job_handler
from app.modules.knowledge.models import Document, DocumentVersion
from app.modules.knowledge.storage_models import KnowledgeOriginal
from app.modules.knowledge.storage_service import release_original, save_original
from app.modules.permission.models import User

JOB_TYPE = "storage_migrate"
JOURNAL_PREFIX = "system/storage_migration"
JOURNAL_FORMAT = "agent-platform-storage-migration"
JOURNAL_VERSION = 1
MIGRATION_SOURCE = "legacy_migrate"
KINDS = ("knowledge", "artifacts")
MODES = ("precheck", "migrate", "rollback")
DEFAULT_LIMIT = 200
LEGACY_PREFIX = "users/"
JOURNAL_KEY_RE = re.compile(
    rf"^{re.escape(JOURNAL_PREFIX)}/([0-9a-f]{{8}}-[0-9a-f]{{4}}-[0-9a-f]{{4}}-"
    r"[0-9a-f]{4}-[0-9a-f]{12})\.json$"
)
UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
)

READY = "ready"
SWITCH_ONLY = "switch_only"
ALREADY = "already"
MIGRATED = "migrated"
UNOWNED = "unowned"
MISSING = "missing_source"
SHARED = "shared_blob"
CONFLICT = "conflict"
FAILED = "failed"
CHANGED = "changed_during_migration"


def _now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _suffix(filename: str) -> str:
    return Path(filename or "").suffix.lower()


@dataclass(slots=True)
class PlanItem:
    kind: str
    resource_id: str
    owner_id: str
    source_key: str
    filename: str
    content_type: str = ""
    version: int | None = None
    sha256: str = ""
    size: int = 0
    target_key: str = ""
    status: str = READY
    reason: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "resource_id": self.resource_id,
            "version": self.version,
            "owner_id": self.owner_id,
            "source_key": self.source_key,
            "target_key": self.target_key,
            "sha256": self.sha256,
            "size": self.size,
            "status": self.status,
            "reason": self.reason,
        }


@dataclass(slots=True)
class Plan:
    items: list[PlanItem] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    blocked_documents: set[str] = field(default_factory=set)


# --------------------------------------------------------------- authorization


async def _authorize_actor(
    session_factory: async_sessionmaker[AsyncSession], user_id: str
) -> None:
    """Cross-user writes need an active superuser (or the system actor)."""

    if not user_id:
        return  # reserved system actor, see Job.user_id documentation
    async with session_factory() as db:
        user = await db.get(User, user_id)
    if user is None or not user.is_active or not user.is_superuser:
        raise JobError(
            "storage_migrate_forbidden",
            "storage migration requires an active superuser",
            retryable=False,
        )


# -------------------------------------------------------------------- planning


def _legacy_documents_filter():
    legacy_versions = select(DocumentVersion.document_id).where(
        DocumentVersion.storage_key.not_like(f"{LEGACY_PREFIX}%")
    )
    return or_(
        Document.storage_key.not_like(f"{LEGACY_PREFIX}%"),
        Document.id.in_(legacy_versions),
    )


def _legacy_artifacts_filter():
    return Artifact.storage_key.not_like(f"{LEGACY_PREFIX}%")


async def _load_rows(
    db: AsyncSession,
    *,
    kinds: Sequence[str],
    document_ids: Sequence[str] | None,
    artifact_ids: Sequence[str] | None,
    limit: int,
) -> tuple[list[Document], dict[str, list[DocumentVersion]], list[Artifact], dict[str, str]]:
    documents: list[Document] = []
    versions: dict[str, list[DocumentVersion]] = {}
    if "knowledge" in kinds:
        query = select(Document).where(Document.status != "deleted")
        if document_ids:
            # An explicit request is the batch; limit caps the actionable
            # slice in run_migration instead of the candidate query, otherwise
            # already-migrated ids would starve later ids forever.
            query = query.where(Document.id.in_(list(document_ids)))
        else:
            # Only rows that still hold a legacy key, so a limited batch always
            # advances: migrated rows drop out of the next run's query.
            query = query.where(_legacy_documents_filter())
            query = query.limit(max(1, limit))
        query = query.order_by(Document.created_at)
        documents = list((await db.scalars(query)).all())
        if documents:
            rows = (
                await db.scalars(
                    select(DocumentVersion)
                    .where(DocumentVersion.document_id.in_([d.id for d in documents]))
                    .order_by(DocumentVersion.version)
                )
            ).all()
            for row in rows:
                versions.setdefault(row.document_id, []).append(row)

    artifacts: list[Artifact] = []
    if "artifacts" in kinds:
        query = select(Artifact).order_by(Artifact.created_at)
        if artifact_ids:
            query = query.where(Artifact.id.in_(list(artifact_ids)))
        else:
            query = query.where(_legacy_artifacts_filter()).limit(max(1, limit))
        artifacts = list((await db.scalars(query)).all())

    owners = {d.owner_id for d in documents} | {a.owner_id for a in artifacts}
    known: dict[str, str] = {}
    if owners:
        for user_id, is_active in (
            await db.execute(select(User.id, User.is_active).where(User.id.in_(owners)))
        ).all():
            known[user_id] = "active" if is_active else "inactive"
    return documents, versions, artifacts, known


async def _remaining_counts(
    db: AsyncSession,
    *,
    kinds: Sequence[str],
    document_ids: Sequence[str] | None,
    artifact_ids: Sequence[str] | None,
) -> dict[str, int]:
    remaining: dict[str, int] = {}
    if "knowledge" in kinds:
        query = select(func.count(Document.id)).where(
            Document.status != "deleted", _legacy_documents_filter()
        )
        if document_ids:
            query = query.where(Document.id.in_(list(document_ids)))
        remaining["documents"] = int(await db.scalar(query) or 0)
    if "artifacts" in kinds:
        query = select(func.count(Artifact.id)).where(_legacy_artifacts_filter())
        if artifact_ids:
            query = query.where(Artifact.id.in_(list(artifact_ids)))
        remaining["artifacts"] = int(await db.scalar(query) or 0)
    return remaining


async def _read_source(storage: StorageBackend, key: str) -> bytes | None:
    try:
        return await storage.get(key)
    except (FileNotFoundError, ValueError, OSError):
        return None


async def _target_state(storage: StorageBackend, key: str) -> tuple[str, str]:
    """Return (state, sha) for a target key: absent | same."""

    if not key:
        return "absent", ""
    data = await _read_source(storage, key)
    if data is None:
        return "absent", ""
    return "same", _sha256(data)


def _owner_status(owner_id: str, known: dict[str, str]) -> str:
    try:
        safe_owner(owner_id)
    except ValueError:
        return UNOWNED
    return "ok" if owner_id in known else UNOWNED


async def _build_plan(
    session_factory: async_sessionmaker[AsyncSession],
    storage: StorageBackend,
    *,
    kinds: Sequence[str] = KINDS,
    document_ids: Sequence[str] | None = None,
    artifact_ids: Sequence[str] | None = None,
    limit: int = DEFAULT_LIMIT,
    allow_shared: bool = False,
) -> Plan:
    """Hash every legacy blob and classify each item, without writing."""

    kinds = tuple(k for k in kinds if k in KINDS) or KINDS
    async with session_factory() as db:
        documents, versions, artifacts, known = await _load_rows(
            db,
            kinds=kinds,
            document_ids=document_ids,
            artifact_ids=artifact_ids,
            limit=limit,
        )

    plan = Plan()
    for document in documents:
        owner_status = _owner_status(document.owner_id, known)
        version_rows = versions.get(document.id, [])
        sources: dict[int, str] = {row.version: row.storage_key for row in version_rows}
        if document.version not in sources:
            sources[document.version] = document.storage_key
        elif document.storage_key != sources[document.version]:
            plan.warnings.append(
                f"document {document.id}: reference and version {document.version} "
                "point at different keys; the document reference is planned and the "
                "mismatch will be refused instead of touching the original"
            )
            sources[document.version] = document.storage_key

        for version, source_key in sorted(sources.items()):
            item = PlanItem(
                kind="knowledge",
                resource_id=document.id,
                owner_id=document.owner_id,
                source_key=source_key,
                filename=document.filename,
                content_type=document.content_type,
                version=version,
            )
            if owner_status == UNOWNED:
                item.status = UNOWNED
                item.reason = "owner is missing, inactive or not a valid storage segment"
            elif not source_key:
                item.status = MISSING
                item.reason = "row has no storage key"
            else:
                data = await _read_source(storage, source_key)
                if data is None:
                    item.status = MISSING
                    item.reason = "legacy file not found in storage"
                else:
                    item.sha256 = _sha256(data)
                    item.size = len(data)
                    item.target_key = object_key(
                        document.owner_id, item.sha256, _suffix(document.filename)
                    )
            plan.items.append(item)

    by_owner_hash: dict[tuple[str, str], set[str]] = {}
    for item in plan.items:
        if item.kind == "knowledge" and item.sha256:
            by_owner_hash.setdefault((item.owner_id, item.sha256), set()).add(item.resource_id)
    shared_hashes = {
        key for key, documents_set in by_owner_hash.items() if len(documents_set) > 1
    }
    if shared_hashes:
        plan.warnings.append(
            f"{len(shared_hashes)} content hash(es) are shared by several documents; "
            "they stay blocked unless allow_shared is set (deleting one reference "
            "would remove the shared blob until the delete path is reference counted)"
        )

    for artifact in artifacts:
        item = PlanItem(
            kind="artifact",
            resource_id=artifact.id,
            owner_id=artifact.owner_id,
            source_key=artifact.storage_key,
            filename=artifact.filename,
            content_type=artifact.content_type or "",
        )
        owner_status = _owner_status(artifact.owner_id, known)
        if owner_status == UNOWNED:
            item.status = UNOWNED
            item.reason = "owner is missing, inactive or not a valid storage segment"
        elif not artifact.storage_key:
            item.status = MISSING
            item.reason = "row has no storage key"
        else:
            data = await _read_source(storage, artifact.storage_key)
            if data is None:
                item.status = MISSING
                item.reason = "legacy file not found in storage"
            else:
                item.sha256 = _sha256(data)
                item.size = len(data)
                item.target_key = artifact_key(
                    artifact.owner_id, artifact.id, artifact.filename
                )
        plan.items.append(item)

    for item in plan.items:
        if item.status in {UNOWNED, MISSING}:
            continue
        if (
            item.kind == "knowledge"
            and (item.owner_id, item.sha256) in shared_hashes
            and not allow_shared
        ):
            item.status = SHARED
            item.reason = "content hash shared with another document"
            plan.blocked_documents.add(item.resource_id)
            continue
        if item.source_key == item.target_key:
            item.status = ALREADY
            continue
        state, target_sha = await _target_state(storage, item.target_key)
        if state == "same" and target_sha == item.sha256:
            item.status = SWITCH_ONLY
        elif state == "same":
            item.status = CONFLICT
            item.reason = "target key already holds different bytes"
        else:
            item.status = READY

    return plan


def _report(
    plan: Plan,
    *,
    mode: str,
    run_id: str | None = None,
    journal_key: str = "",
    remaining: dict[str, int] | None = None,
) -> dict[str, Any]:
    counts: dict[str, int] = {}
    for item in plan.items:
        counts[item.status] = counts.get(item.status, 0) + 1
    needs_review = [
        item.as_dict()
        for item in plan.items
        if item.status in {UNOWNED, SHARED, CONFLICT, MISSING}
    ]
    return {
        "generated_at": _now(),
        "mode": mode,
        "run_id": run_id,
        "journal_key": journal_key,
        "counts": counts,
        "items": [item.as_dict() for item in plan.items],
        "warnings": plan.warnings,
        "needs_review": needs_review,
        "blocked_documents": sorted(plan.blocked_documents),
        "bytes": sum(item.size for item in plan.items),
        "remaining": remaining or {},
        "ok": counts.get(FAILED, 0) == 0 and counts.get(CONFLICT, 0) == 0,
    }


async def precheck(
    session_factory: async_sessionmaker[AsyncSession],
    storage: StorageBackend,
    *,
    kinds: Sequence[str] = KINDS,
    document_ids: Sequence[str] | None = None,
    artifact_ids: Sequence[str] | None = None,
    limit: int = DEFAULT_LIMIT,
    allow_shared: bool = False,
) -> dict[str, Any]:
    """Read-only report used by admins and the ``precheck`` job mode."""

    plan = await _build_plan(
        session_factory,
        storage,
        kinds=kinds,
        document_ids=document_ids,
        artifact_ids=artifact_ids,
        limit=limit,
        allow_shared=allow_shared,
    )
    async with session_factory() as db:
        remaining = await _remaining_counts(
            db, kinds=kinds, document_ids=document_ids, artifact_ids=artifact_ids
        )
    return _report(plan, mode="precheck", remaining=remaining)


# ------------------------------------------------------------------- migration


async def _copy_verified(storage: StorageBackend, item: PlanItem) -> str:
    """Copy (or reuse) one blob and verify the target bytes; returns target key."""

    data = await storage.get(item.source_key)
    if _sha256(data) != item.sha256:
        raise ValueError("source changed since precheck")
    state, target_sha = await _target_state(storage, item.target_key)
    if state == "same" and target_sha != item.sha256:
        raise ValueError("target exists with different bytes")
    if state == "absent":
        await storage.put(item.target_key, data, item.content_type or "application/octet-stream")
    stored = await storage.get(item.target_key)
    if len(stored) != item.size or _sha256(stored) != item.sha256:
        raise ValueError("copied blob failed size/hash verification")
    return item.target_key


def _changed(item: PlanItem, reason: str) -> PlanItem:
    item.status = CHANGED
    item.reason = reason
    return item


async def _migrate_knowledge_item(
    session_factory: async_sessionmaker[AsyncSession],
    storage: StorageBackend,
    item: PlanItem,
) -> PlanItem:
    data = await storage.get(item.source_key)
    if _sha256(data) != item.sha256:
        return _changed(item, "source changed since precheck")
    version_number = item.version or 1

    # Consistency first: a diverged document/version pair must not mutate the
    # original record. save_original and the reference switch share one
    # transaction, so a failed compare-and-swap rolls the original back too.
    async with session_factory() as db:
        document = await db.get(Document, item.resource_id)
        if document is None or document.status == "deleted":
            return _changed(item, "document disappeared before migration")
        if document.owner_id != item.owner_id:
            item.status = CONFLICT
            item.reason = "document owner changed before migration"
            return item
        version_row = await db.scalar(
            select(DocumentVersion).where(
                DocumentVersion.document_id == document.id,
                DocumentVersion.version == version_number,
            )
        )
        if version_row is not None and version_row.storage_key != item.source_key:
            return _changed(item, "version reference diverged; original left untouched")
        if document.version == version_number and document.storage_key != item.source_key:
            return _changed(item, "document reference diverged; original left untouched")

        original = await save_original(
            db,
            storage,
            owner_id=item.owner_id,
            document_id=document.id,
            version=version_number,
            filename=document.filename,
            data=data,
            content_type=document.content_type,
            source=MIGRATION_SOURCE,
        )
        target_key = original.storage_key

        if version_row is not None:
            result = await db.execute(
                update(DocumentVersion)
                .where(
                    DocumentVersion.id == version_row.id,
                    DocumentVersion.storage_key == item.source_key,
                )
                .values(storage_key=target_key)
            )
            if result.rowcount != 1:
                await db.rollback()
                return _changed(item, "version reference changed during migration")
        if document.version == version_number:
            result = await db.execute(
                update(Document)
                .where(
                    Document.id == document.id,
                    Document.owner_id == item.owner_id,
                    Document.storage_key == item.source_key,
                )
                .values(storage_key=target_key)
            )
            if result.rowcount != 1:
                await db.rollback()
                return _changed(item, "document reference changed during migration")
        await db.commit()

    stored = await storage.get(target_key)
    if len(stored) != item.size or _sha256(stored) != item.sha256:
        raise ValueError("stored original failed size/hash verification")
    item.target_key = target_key
    item.status = MIGRATED
    return item


async def _migrate_artifact_item(
    session_factory: async_sessionmaker[AsyncSession],
    storage: StorageBackend,
    item: PlanItem,
) -> PlanItem:
    async with session_factory() as db:
        artifact = await db.get(Artifact, item.resource_id)
        if artifact is None:
            return _changed(item, "artifact disappeared before migration")
        if artifact.owner_id != item.owner_id:
            item.status = CONFLICT
            item.reason = "artifact owner changed before migration"
            return item
        if artifact.storage_key != item.source_key:
            return _changed(item, "artifact reference diverged; original left untouched")

    target_key = await _copy_verified(storage, item)
    async with session_factory() as db:
        result = await db.execute(
            update(Artifact)
            .where(
                Artifact.id == item.resource_id,
                Artifact.owner_id == item.owner_id,
                Artifact.storage_key == item.source_key,
            )
            .values(storage_key=target_key)
        )
        if result.rowcount != 1:
            await db.rollback()
            return _changed(item, "artifact reference changed during migration")
        await db.commit()
    item.target_key = target_key
    item.status = MIGRATED
    return item


def _journal_entries(items: Iterable[PlanItem]) -> list[dict[str, Any]]:
    return [
        {
            "kind": item.kind,
            "resource_id": item.resource_id,
            "version": item.version,
            "owner_id": item.owner_id,
            "previous_key": item.source_key,
            "target_key": item.target_key,
            "sha256": item.sha256,
            "size": item.size,
        }
        for item in items
    ]


async def run_migration(
    session_factory: async_sessionmaker[AsyncSession],
    storage: StorageBackend,
    *,
    kinds: Sequence[str] = KINDS,
    document_ids: Sequence[str] | None = None,
    artifact_ids: Sequence[str] | None = None,
    limit: int = DEFAULT_LIMIT,
    allow_shared: bool = False,
    dry_run: bool = False,
    run_id: str | None = None,
) -> dict[str, Any]:
    """Copy, verify and switch references; originals are always retained."""

    plan = await _build_plan(
        session_factory,
        storage,
        kinds=kinds,
        document_ids=document_ids,
        artifact_ids=artifact_ids,
        limit=limit,
        allow_shared=allow_shared,
    )
    actionable = [
        item for item in plan.items if item.status in {READY, SWITCH_ONLY}
    ][: max(1, limit)]
    async with session_factory() as db:
        remaining = await _remaining_counts(
            db, kinds=kinds, document_ids=document_ids, artifact_ids=artifact_ids
        )
    if dry_run or not actionable:
        report = _report(
            plan,
            mode="precheck" if dry_run else "migrate",
            remaining=remaining,
        )
        report["actionable"] = len(actionable)
        return report

    run_id = run_id or new_id()
    if not UUID_RE.fullmatch(run_id):
        raise ValueError("run_id must be a UUID")
    journal_key = validate_key(f"{JOURNAL_PREFIX}/{run_id}.json")
    journal = {
        "format": JOURNAL_FORMAT,
        "version": JOURNAL_VERSION,
        "run_id": run_id,
        "created_at": _now(),
        "entries": _journal_entries(actionable),
    }
    await storage.put(
        journal_key,
        (json.dumps(journal, indent=2, sort_keys=True) + "\n").encode("utf-8"),
        "application/json",
    )

    for item in actionable:
        try:
            if item.kind == "knowledge":
                await _migrate_knowledge_item(session_factory, storage, item)
            else:
                await _migrate_artifact_item(session_factory, storage, item)
        except FileNotFoundError:
            item.status = MISSING
            item.reason = "legacy file vanished during migration"
        except Exception as error:  # noqa: BLE001 - reported per item, run continues
            item.status = FAILED
            item.reason = f"{type(error).__name__}: {error}"

    async with session_factory() as db:
        remaining = await _remaining_counts(
            db, kinds=kinds, document_ids=document_ids, artifact_ids=artifact_ids
        )
    report = _report(
        plan, mode="migrate", run_id=run_id, journal_key=journal_key, remaining=remaining
    )
    report["actionable"] = len(actionable)
    report["legacy_files_retained"] = report["counts"].get(MIGRATED, 0)
    report_path = validate_key(f"{JOURNAL_PREFIX}/{run_id}-report.json")
    await storage.put(
        report_path,
        (json.dumps(report, indent=2, sort_keys=True, default=str) + "\n").encode("utf-8"),
        "application/json",
    )
    report["report_key"] = report_path
    report["ok"] = (
        report["counts"].get(FAILED, 0) == 0
        and report["counts"].get(CONFLICT, 0) == 0
        and report["counts"].get(CHANGED, 0) == 0
    )
    return report


# -------------------------------------------------------------------- rollback


def journal_key_for(run_id: str) -> str:
    if not UUID_RE.fullmatch(run_id or ""):
        raise ValueError("run_id must be a UUID")
    return validate_key(f"{JOURNAL_PREFIX}/{run_id}.json")


def _journal_key_from_payload(payload: dict[str, Any]) -> str:
    """Resolve only tool-generated journal keys; never a caller-chosen path."""

    run_id = str(payload.get("run_id") or "")
    explicit = str(payload.get("journal_key") or "")
    if explicit:
        match = JOURNAL_KEY_RE.fullmatch(explicit)
        if not match:
            raise JobError(
                "storage_migrate_payload",
                "journal_key must be a tool-generated storage_migration journal",
                retryable=False,
            )
        if run_id and run_id != match.group(1):
            raise JobError(
                "storage_migrate_payload",
                "run_id and journal_key refer to different runs",
                retryable=False,
            )
        run_id = match.group(1)
    if not UUID_RE.fullmatch(run_id):
        raise JobError(
            "storage_migrate_payload",
            "run_id (or a tool-generated journal_key) is required for rollback",
            retryable=False,
        )
    return journal_key_for(run_id)


async def _load_journal(
    storage: StorageBackend, journal_key: str
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    match = JOURNAL_KEY_RE.fullmatch(journal_key)
    if not match:
        raise JobError("storage_migrate_payload", "invalid journal key", retryable=False)
    try:
        raw = await storage.get(validate_key(journal_key))
    except (FileNotFoundError, ValueError, OSError) as error:
        raise JobError(
            "storage_migrate_journal_missing",
            f"migration journal not found: {journal_key}",
            retryable=False,
        ) from error
    try:
        journal = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise JobError(
            "storage_migrate_journal_invalid", "migration journal is not JSON", retryable=False
        ) from error
    if (
        not isinstance(journal, dict)
        or journal.get("format") != JOURNAL_FORMAT
        or journal.get("version") != JOURNAL_VERSION
        or journal.get("run_id") != match.group(1)
        or not isinstance(journal.get("entries"), list)
    ):
        raise JobError(
            "storage_migrate_journal_invalid",
            "migration journal header does not match this tool",
            retryable=False,
        )
    entries: list[dict[str, Any]] = []
    for entry in journal["entries"]:
        if not isinstance(entry, dict):
            raise JobError(
                "storage_migrate_journal_invalid",
                "migration journal entry is not an object",
                retryable=False,
            )
        kind = entry.get("kind")
        owner = str(entry.get("owner_id") or "")
        previous = str(entry.get("previous_key") or "")
        target = str(entry.get("target_key") or "")
        try:
            safe_owner(owner)
            validate_key(previous)
            validate_key(target)
        except (TypeError, ValueError) as error:
            raise JobError(
                "storage_migrate_journal_invalid",
                "migration journal keys are not safe storage keys",
                retryable=False,
            ) from error
        if kind not in {"knowledge", "artifact"}:
            raise JobError(
                "storage_migrate_journal_invalid",
                "migration journal has an unknown entry kind",
                retryable=False,
            )
        if owner_from_key(target) != owner:
            raise JobError(
                "storage_migrate_journal_invalid",
                "migration journal target crosses an owner boundary",
                retryable=False,
            )
        entries.append(entry)
    return journal, entries


async def rollback_migration(
    session_factory: async_sessionmaker[AsyncSession],
    storage: StorageBackend,
    journal_key: str,
) -> dict[str, Any]:
    """Revert references recorded in the journal; both copies stay on disk."""

    journal, entries = await _load_journal(storage, journal_key)
    reverted: list[str] = []
    skipped: list[dict[str, str]] = []

    for entry in entries:
        kind = entry["kind"]
        resource_id = entry["resource_id"]
        previous = entry["previous_key"]
        target = entry["target_key"]
        version = entry.get("version")
        try:
            async with session_factory() as db:
                if kind == "knowledge":
                    document = await db.get(Document, resource_id)
                    if document is None:
                        skipped.append({"resource_id": resource_id, "reason": "missing document"})
                        continue
                    version_row = await db.scalar(
                        select(DocumentVersion).where(
                            DocumentVersion.document_id == resource_id,
                            DocumentVersion.version == version,
                        )
                    )
                    current = version_row.storage_key if version_row else document.storage_key
                    if current != target and document.storage_key != target:
                        skipped.append(
                            {
                                "resource_id": resource_id,
                                "reason": "reference changed after migration",
                            }
                        )
                        continue
                    if version_row is not None and version_row.storage_key == target:
                        version_row.storage_key = previous
                    if document.storage_key == target:
                        document.storage_key = previous
                    original = await db.scalar(
                        select(KnowledgeOriginal).where(
                            KnowledgeOriginal.document_id == resource_id,
                            KnowledgeOriginal.version == version,
                        )
                    )
                    if original is not None and original.storage_key == target:
                        await release_original(db, storage, original)
                        await db.delete(original)
                    await db.commit()
                else:
                    artifact = await db.get(Artifact, resource_id)
                    if artifact is None:
                        skipped.append({"resource_id": resource_id, "reason": "missing artifact"})
                        continue
                    if artifact.storage_key != target:
                        skipped.append(
                            {
                                "resource_id": resource_id,
                                "reason": "reference changed after migration",
                            }
                        )
                        continue
                    artifact.storage_key = previous
                    await db.commit()
            reverted.append(resource_id)
        except Exception as error:  # noqa: BLE001 - one failure must not hide others
            skipped.append(
                {"resource_id": resource_id, "reason": f"{type(error).__name__}: {error}"}
            )

    report = {
        "generated_at": _now(),
        "mode": "rollback",
        "journal_key": journal_key,
        "run_id": journal.get("run_id"),
        "reverted": len(reverted),
        "skipped": skipped,
        "ok": not skipped,
    }
    return report


# ---------------------------------------------------------------------- job IO


async def storage_migrate_handler(ctx: JobContext) -> dict[str, Any]:
    """Persistent ``storage_migrate`` handler invoked by the job worker."""

    from app.infrastructure.storage.local import get_storage

    await _authorize_actor(ctx.session_factory, ctx.user_id)

    payload = dict(ctx.payload or {})
    mode = str(payload.get("mode") or "precheck")
    if mode not in MODES:
        raise JobError(
            "storage_migrate_payload",
            f"unknown storage_migrate mode: {mode!r}",
            retryable=False,
        )
    storage = get_storage()
    kinds = [k for k in (payload.get("kinds") or list(KINDS)) if k in KINDS]
    if not kinds:
        raise JobError(
            "storage_migrate_payload",
            "kinds must contain knowledge and/or artifacts",
            retryable=False,
        )
    ctx.raise_if_stopped()

    if mode == "rollback":
        journal_key = _journal_key_from_payload(payload)
        report = await rollback_migration(ctx.session_factory, storage, journal_key)
    else:
        report = await run_migration(
            ctx.session_factory,
            storage,
            kinds=kinds,
            document_ids=payload.get("document_ids"),
            artifact_ids=payload.get("artifact_ids"),
            limit=int(payload.get("limit") or DEFAULT_LIMIT),
            allow_shared=bool(payload.get("allow_shared")),
            dry_run=mode == "precheck" or bool(payload.get("dry_run")),
            run_id=payload.get("run_id"),
        )

    if not report.get("ok"):
        counts = report.get("counts", {})
        transient = counts.get(FAILED, 0) or counts.get(CHANGED, 0)
        if mode == "rollback" and report.get("skipped"):
            transient = 0
        if transient:
            raise JobError(
                "storage_migrate_failed",
                f"storage_migrate {mode} finished with failures; report: "
                f"{report.get('report_key') or report.get('journal_key') or '-'}",
                retryable=True,
            )
        raise JobError(
            "storage_migrate_review_required",
            f"storage_migrate {mode} needs review: "
            f"{len(report.get('needs_review') or []) or len(report.get('skipped') or [])} item(s), "
            f"journal {report.get('journal_key') or '-'}",
            retryable=False,
        )
    return report


def register_storage_migrate_handler() -> None:
    """Hook for the job-system bootstrap (owned by the jobs worker)."""

    register_job_handler(JOB_TYPE, storage_migrate_handler)


async def enqueue_storage_migrate(
    db: AsyncSession,
    *,
    user_id: str,
    payload: dict[str, Any] | None = None,
    idempotency_key: str | None = None,
) -> Any:
    """Convenience wrapper; only an active superuser may enqueue a run."""

    if not user_id:
        raise ValueError("storage migration requires an authenticated superuser")
    user = await db.get(User, user_id)
    if user is None or not user.is_active or not user.is_superuser:
        raise PermissionError("storage migration requires an active superuser")
    mode = str((payload or {}).get("mode") or "precheck")
    if mode not in MODES:
        raise ValueError(f"unknown storage_migrate mode: {mode!r}")
    from app.modules.jobs.service import JobService

    return await JobService(db).enqueue(
        user_id=user_id,
        job_type=JOB_TYPE,
        payload=payload or {"mode": "precheck"},
        idempotency_key=idempotency_key,
    )


__all__ = [
    "JOB_TYPE",
    "JOURNAL_PREFIX",
    "journal_key_for",
    "enqueue_storage_migrate",
    "precheck",
    "register_storage_migrate_handler",
    "rollback_migration",
    "run_migration",
    "storage_migrate_handler",
]
