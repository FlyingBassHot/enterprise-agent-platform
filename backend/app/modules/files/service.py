"""Personal, server-side file space with quotas and directory-level ACLs."""

from __future__ import annotations

import asyncio
import inspect
import os
import re
import tempfile
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from fastapi import UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.contracts import UserContext
from app.core.exceptions import (
    ConflictError,
    NotFoundError,
    PayloadTooLargeError,
    PermissionDeniedError,
    ValidationError,
)
from app.core.ids import new_id
from app.modules.audit_log.service import AuditService
from app.modules.execution.repository import ExecutionRepository
from app.modules.files.models import KIND_DIR, KIND_FILE, DirectoryPermission, FileMetadata
from app.modules.files.paths import normalize_relative, safe_entry, safe_target
from app.modules.files.repository import FilesRepository
from app.modules.files.schemas import (
    AuthorizedDirectoryOut,
    DirectoryPermissionIn,
    DirectoryPermissionOut,
    FileEntryOut,
    FileListingOut,
    StorageQuotaOut,
)
from app.modules.permission.models import User

_CHUNK_SIZE = 1024 * 1024
_OWNER_PATTERN = re.compile(r"^[A-Za-z0-9._-]+$")
_LOCKS: dict[tuple[int, str, str], asyncio.Lock] = {}
_SCANNED: set[tuple[int, str]] = set()
_PERMISSION_CODES = frozenset({"READ", "WRITE", "CREATE", "DELETE", "DOWNLOAD"})


def _loop_lock(kind: str, owner_id: str) -> asyncio.Lock:
    """Per-event-loop lock: asyncio primitives cannot cross loops in tests."""

    key = (id(asyncio.get_running_loop()), kind, owner_id)
    lock = _LOCKS.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _LOCKS[key] = lock
    return lock


def _parent_path(path: str) -> str:
    parent = PurePosixPath(path).parent.as_posix()
    return "" if parent == "." else parent


def _base_name(path: str) -> str:
    return PurePosixPath(path).name


class FilesService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.repo = FilesRepository(db)
        self.executions = ExecutionRepository(db)
        self.audit = AuditService(db)

    # ------------------------------------------------------------------- paths

    @staticmethod
    def normalize_path(raw: str | None) -> str:
        path = normalize_relative(raw)
        if path == PurePosixPath("."):
            return ""
        if any(len(part) > 255 for part in path.parts):
            raise ValidationError("A path component is too long")
        return path.as_posix()

    def owner_root(self, owner_id: str) -> Path:
        if not owner_id or not _OWNER_PATTERN.fullmatch(owner_id) or owner_id in {".", ".."}:
            raise ValidationError("Invalid user id")
        base = Path(get_settings().storage_dir).expanduser()
        base.mkdir(parents=True, exist_ok=True)
        base = base.resolve()
        home = base / "users" / owner_id
        root = home / "data"
        root.mkdir(parents=True, exist_ok=True)
        (home / "profile").mkdir(parents=True, exist_ok=True)
        try:
            root.resolve().relative_to(base)
        except (OSError, ValueError) as exc:
            raise ValidationError("Invalid user storage path") from exc
        return root.resolve()

    def _target(self, root: Path, path: str) -> Path:
        relative = PurePosixPath(path) if path else PurePosixPath(".")
        return safe_target(root, relative)

    def _entry(self, root: Path, path: str) -> Path:
        relative = PurePosixPath(path) if path else PurePosixPath(".")
        return safe_entry(root, relative)

    @staticmethod
    def _to_out(row: FileMetadata) -> FileEntryOut:
        return FileEntryOut(
            id=row.id,
            owner_id=row.owner_id,
            parent_id=row.parent_id,
            name=row.name,
            path=row.virtual_path,
            kind=row.kind,  # type: ignore[arg-type]
            size=row.size,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )

    # --------------------------------------------------------- metadata scan

    async def ensure_owner(self, owner_id: str) -> None:
        key = (id(asyncio.get_running_loop()), owner_id)
        if key in _SCANNED:
            return
        async with _loop_lock("scan", owner_id):
            if key in _SCANNED:
                return
            await self._scan_owner(owner_id)
            _SCANNED.add(key)

    async def _scan_owner(self, owner_id: str) -> None:
        root = self.owner_root(owner_id)
        rows = {
            row.virtual_path: row
            for row in await self.repo.list_owner_entries(owner_id)
        }
        seen: set[str] = {""}

        root_row = rows.get("")
        if root_row is None:
            root_row = FileMetadata(
                id=new_id(),
                owner_id=owner_id,
                parent_id=None,
                name="",
                virtual_path="",
                kind=KIND_DIR,
                size=0,
            )
            self.repo.add(root_row)
            rows[""] = root_row
        else:
            root_row.kind = KIND_DIR
            root_row.size = 0

        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            base = Path(dirpath)
            dirnames[:] = sorted(
                name for name in dirnames if not (base / name).is_symlink()
            )
            filenames = sorted(
                name for name in filenames if not (base / name).is_symlink()
            )
            parent_path = "" if base == root else base.relative_to(root).as_posix()
            parent_row = rows.get(parent_path)
            if parent_row is None:
                continue

            for name in dirnames:
                path = name if parent_path == "" else f"{parent_path}/{name}"
                seen.add(path)
                row = rows.get(path)
                if row is None:
                    row = FileMetadata(
                        id=new_id(),
                        owner_id=owner_id,
                        parent_id=parent_row.id,
                        name=name,
                        virtual_path=path,
                        kind=KIND_DIR,
                        size=0,
                    )
                    self.repo.add(row)
                    rows[path] = row
                else:
                    row.parent_id = parent_row.id
                    row.name = name
                    row.kind = KIND_DIR
                    row.size = 0

            for name in filenames:
                path = name if parent_path == "" else f"{parent_path}/{name}"
                seen.add(path)
                try:
                    size = (base / name).stat().st_size
                except OSError:
                    continue
                row = rows.get(path)
                if row is None:
                    row = FileMetadata(
                        id=new_id(),
                        owner_id=owner_id,
                        parent_id=parent_row.id,
                        name=name,
                        virtual_path=path,
                        kind=KIND_FILE,
                        size=size,
                    )
                    self.repo.add(row)
                    rows[path] = row
                else:
                    row.parent_id = parent_row.id
                    row.name = name
                    row.kind = KIND_FILE
                    row.size = size

        stale = [row for path, row in rows.items() if path not in seen]
        for row in sorted(
            stale, key=lambda item: item.virtual_path.count("/"), reverse=True
        ):
            await self.repo.delete_permissions_for_directory(row.id)
            await self.db.delete(row)
        await self.db.commit()

    # ------------------------------------------------------- agent-side writes

    @staticmethod
    def invalidate_owner(owner_id: str) -> None:
        """Force the next ``ensure_owner`` to rescan this owner's root."""

        _SCANNED.discard((id(asyncio.get_running_loop()), owner_id))

    @staticmethod
    def invalidate_all() -> None:
        _SCANNED.clear()

    @classmethod
    async def note_workspace_write(cls, actor: UserContext) -> None:
        """Agent wrote into the owner's root; reconcile metadata on next read."""

        cls.invalidate_owner(actor.user_id)

    @classmethod
    async def note_workspace_delete(cls, actor: UserContext) -> None:
        """Agent removed files from the owner's root; reconcile on next read."""

        cls.invalidate_owner(actor.user_id)

    async def assert_workspace_quota(
        self,
        actor: UserContext,
        relative_path: str,
        new_size: int,
        old_size: int = 0,
    ) -> None:
        """Raise when an agent write would push the owner over their quota."""

        await self.ensure_owner(actor.user_id)
        used = await self.repo.sum_file_sizes(actor.user_id)
        used += await self.executions.sum_artifact_size(actor.user_id)
        limit = await self._quota_limit(actor.user_id)
        if used - old_size + max(new_size, 0) > limit:
            raise PayloadTooLargeError(
                "Storage quota exceeded; "
                f"{relative_path or 'file'} does not fit in the remaining space"
            )

    # ------------------------------------------------------------ authorization

    async def _resolve_owner(
        self, actor: UserContext, path: str, owner_id: str | None
    ) -> str:
        if owner_id:
            return owner_id
        own = actor.user_id
        if path == "":
            return own
        await self.ensure_owner(own)
        if await self.repo.get_entry(own, path) is not None:
            return own
        best: tuple[int, str] | None = None
        for permission, directory in await self.repo.grants_for_grantee(actor.user_id):
            if permission.owner_id == own:
                continue
            base = directory.virtual_path
            if base and path != base and not path.startswith(f"{base}/"):
                continue
            if best is None or len(base) > best[0]:
                best = (len(base), permission.owner_id)
        return best[1] if best is not None else own

    @staticmethod
    def _chain(directory_path: str) -> list[str]:
        if directory_path == "":
            return [""]
        parts = directory_path.split("/")
        return ["/".join(parts[: index + 1]) for index in range(len(parts))]

    async def _effective_permissions(
        self, owner_id: str, directory_path: str, grantee_id: str
    ) -> set[str]:
        chain = self._chain(directory_path)
        directories = await self.repo.list_directories(owner_id, chain)
        by_path = {directory.virtual_path: directory for directory in directories}
        grants = await self.repo.permissions_for_directories(
            [by_path[path].id for path in chain if path in by_path], grantee_id
        )
        by_directory = {grant.directory_id: grant for grant in grants}

        allowed: set[str] = set()
        denied: set[str] = set()
        last_index = len(chain) - 1
        for index, path in enumerate(chain):
            directory = by_path.get(path)
            if directory is None:
                continue
            grant = by_directory.get(directory.id)
            if grant is None:
                continue
            if not grant.inherit and index != last_index:
                continue
            denied.update(code for code in grant.deny if code in _PERMISSION_CODES)
            allowed.update(code for code in grant.allow if code in _PERMISSION_CODES)
        return allowed - denied

    async def _require(
        self,
        actor: UserContext,
        owner_id: str,
        directory_path: str,
        codes: Iterable[str],
    ) -> None:
        if actor.user_id == owner_id:
            return
        effective = await self._effective_permissions(
            owner_id, directory_path, actor.user_id
        )
        needed = set(codes)
        if effective.isdisjoint(needed):
            raise PermissionDeniedError(
                "Missing directory permission: " + ", ".join(sorted(needed))
            )

    async def _audit(
        self,
        actor: UserContext,
        action: str,
        resource_id: str | None,
        details: dict[str, object],
    ) -> None:
        await self.audit.record(
            actor_id=actor.user_id,
            actor_username=actor.username,
            action=action,
            resource_type="file",
            resource_id=resource_id,
            details=details,
            commit=False,
        )

    # ------------------------------------------------------------------ listing

    async def list_directory(
        self, actor: UserContext, *, path: str | None = None, owner_id: str | None = None
    ) -> FileListingOut:
        relative = self.normalize_path(path)
        owner = await self._resolve_owner(actor, relative, owner_id)
        await self.ensure_owner(owner)
        root = self.owner_root(owner)
        self._target(root, relative)
        row = await self.repo.get_entry(owner, relative)
        if row is None:
            raise NotFoundError("Path not found")
        if row.kind != KIND_DIR:
            raise ValidationError("Path is not a directory")
        await self._require(actor, owner, relative, ("READ",))
        children = await self.repo.list_children(owner, row.id)
        return FileListingOut(
            owner_id=owner,
            path=relative,
            name=row.name,
            entries=[self._to_out(child) for child in children],
        )

    async def download_path(
        self, actor: UserContext, *, path: str, owner_id: str | None = None
    ) -> Path:
        relative = self.normalize_path(path)
        if relative == "":
            raise ValidationError("A file path is required")
        owner = await self._resolve_owner(actor, relative, owner_id)
        await self.ensure_owner(owner)
        root = self.owner_root(owner)
        target = self._target(root, relative)
        row = await self.repo.get_entry(owner, relative)
        if row is None or row.kind != KIND_FILE:
            raise NotFoundError("File not found")
        if not target.is_file():
            raise NotFoundError("File not found")
        await self._require(actor, owner, _parent_path(relative), ("READ", "DOWNLOAD"))
        return target

    # -------------------------------------------------------------- filesystem

    async def create_directory(
        self,
        actor: UserContext,
        *,
        path: str,
        owner_id: str | None = None,
    ) -> FileEntryOut:
        relative = self.normalize_path(path)
        if relative == "":
            raise ValidationError("A directory path is required")
        owner = await self._resolve_owner(actor, relative, owner_id)
        await self.ensure_owner(owner)
        root = self.owner_root(owner)
        entry = self._entry(root, relative)
        parent_path = _parent_path(relative)
        parent = await self.repo.get_entry(owner, parent_path)
        if parent is None or parent.kind != KIND_DIR:
            raise NotFoundError("Parent directory not found")
        if entry.exists() or entry.is_symlink() or await self.repo.get_entry(owner, relative):
            raise ConflictError("Path already exists")
        await self._require(actor, owner, parent_path, ("CREATE",))

        entry.mkdir()
        row = FileMetadata(
            id=new_id(),
            owner_id=owner,
            parent_id=parent.id,
            name=_base_name(relative),
            virtual_path=relative,
            kind=KIND_DIR,
            size=0,
        )
        self.repo.add(row)
        await self._audit(
            actor,
            "file.directory.create",
            row.id,
            {"owner_id": owner, "path": relative},
        )
        await self.db.commit()
        return self._to_out(row)

    async def upload(
        self,
        actor: UserContext,
        upload: UploadFile,
        *,
        path: str,
        owner_id: str | None = None,
    ) -> FileEntryOut:
        relative = self.normalize_path(path)
        if relative == "":
            raise ValidationError("An upload path is required")
        owner = await self._resolve_owner(actor, relative, owner_id)
        await self.ensure_owner(owner)
        root = self.owner_root(owner)
        entry = self._entry(root, relative)
        if entry.is_symlink():
            raise ValidationError("Upload target cannot be a symbolic link")
        if entry.exists() and entry.is_dir():
            raise ValidationError("Upload path is a directory")

        parent_path = _parent_path(relative)
        parent = await self.repo.get_entry(owner, parent_path)
        if parent is None or parent.kind != KIND_DIR:
            raise NotFoundError("Parent directory not found")
        existing = await self.repo.get_entry(owner, relative)
        needed = ("WRITE",) if existing is not None else ("CREATE",)
        await self._require(actor, owner, parent_path, needed)

        max_bytes = get_settings().max_upload_mb * 1024 * 1024
        tmp_dir = root.parent / "tmp"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        handle, tmp_name = tempfile.mkstemp(prefix=".upload-", dir=tmp_dir)
        total = 0
        try:
            with os.fdopen(handle, "wb") as stream:
                while True:
                    chunk = await upload.read(_CHUNK_SIZE)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        raise PayloadTooLargeError(
                            f"File exceeds the {get_settings().max_upload_mb} MB limit"
                        )
                    stream.write(chunk)

            async with _loop_lock("quota", owner):
                # End read snapshots so usage includes concurrently committed files.
                await self.db.rollback()
                parent = await self.repo.get_entry(owner, parent_path)
                if parent is None or parent.kind != KIND_DIR:
                    raise NotFoundError("Parent directory not found")
                existing = await self.repo.get_entry(owner, relative)
                needs_write = existing is not None or entry.exists()
                await self._require(
                    actor,
                    owner,
                    parent_path,
                    ("WRITE",) if needs_write else ("CREATE",),
                )
                previous = existing.size if existing is not None else 0
                used = await self.repo.sum_file_sizes(owner)
                used += await self.executions.sum_artifact_size(owner)
                limit = await self._quota_limit(owner)
                if used + total - previous > limit:
                    raise PayloadTooLargeError(
                        "Storage quota exceeded; remove files before uploading"
                    )

                os.replace(tmp_name, entry)
                tmp_name = ""
                now = datetime.now(UTC)
                if existing is not None:
                    existing.size = total
                    existing.updated_at = now
                    row = existing
                else:
                    row = FileMetadata(
                        id=new_id(),
                        owner_id=owner,
                        parent_id=parent.id,
                        name=_base_name(relative),
                        virtual_path=relative,
                        kind=KIND_FILE,
                        size=total,
                    )
                    self.repo.add(row)
                await self._audit(
                    actor,
                    "file.upload",
                    row.id,
                    {
                        "owner_id": owner,
                        "path": relative,
                        "size": total,
                        "overwrite": existing is not None,
                    },
                )
                await self.db.commit()
            return self._to_out(row)
        finally:
            if tmp_name and os.path.exists(tmp_name):
                os.unlink(tmp_name)

    async def move(
        self,
        actor: UserContext,
        *,
        path: str,
        new_path: str,
        owner_id: str | None = None,
    ) -> FileEntryOut:
        source = self.normalize_path(path)
        destination = self.normalize_path(new_path)
        if source == "" or destination == "":
            raise ValidationError("Source and destination paths are required")
        owner = await self._resolve_owner(actor, source, owner_id)
        await self.ensure_owner(owner)
        root = self.owner_root(owner)
        row = await self.repo.get_entry(owner, source)
        if row is None:
            raise NotFoundError("File not found")
        if row.kind == KIND_DIR and (
            destination == source or destination.startswith(f"{source}/")
        ):
            raise ValidationError("A directory cannot be moved into itself")

        source_parent = _parent_path(source)
        destination_parent = _parent_path(destination)
        parent_row = await self.repo.get_entry(owner, destination_parent)
        if parent_row is None or parent_row.kind != KIND_DIR:
            raise NotFoundError("Destination directory not found")
        await self._require(actor, owner, source_parent, ("WRITE",))
        await self._require(actor, owner, destination_parent, ("WRITE",))

        source_path = self._entry(root, source)
        destination_path = self._entry(root, destination)
        if (
            await self.repo.get_entry(owner, destination) is not None
            or destination_path.exists()
            or destination_path.is_symlink()
        ):
            raise ConflictError("Destination already exists")

        os.rename(source_path, destination_path)
        for item in await self.repo.list_subtree(owner, source):
            item.virtual_path = destination + item.virtual_path[len(source):]
            if item.virtual_path == destination:
                item.parent_id = parent_row.id
                item.name = _base_name(destination)
        await self._audit(
            actor,
            "file.rename",
            row.id,
            {
                "owner_id": owner,
                "path": source,
                "new_path": destination,
                "kind": row.kind,
            },
        )
        await self.db.commit()
        return self._to_out(row)

    async def delete(
        self, actor: UserContext, *, path: str, owner_id: str | None = None
    ) -> None:
        relative = self.normalize_path(path)
        if relative == "":
            raise ValidationError("A file path is required")
        owner = await self._resolve_owner(actor, relative, owner_id)
        await self.ensure_owner(owner)
        root = self.owner_root(owner)
        entry = self._entry(root, relative)
        row = await self.repo.get_entry(owner, relative)
        if row is None:
            raise NotFoundError("File not found")
        parent_path = _parent_path(relative)
        await self._require(actor, owner, parent_path, ("DELETE",))

        if row.kind == KIND_DIR:
            if entry.is_symlink():
                raise ValidationError("Path cannot be a symbolic link")
            if not entry.is_dir():
                raise NotFoundError("Directory not found")
            if any(entry.iterdir()):
                raise ConflictError("Directory is not empty")
            entry.rmdir()
            await self.repo.delete_permissions_for_directory(row.id)
        else:
            if entry.is_symlink():
                raise ValidationError("Path cannot be a symbolic link")
            if not entry.is_file():
                raise NotFoundError("File not found")
            entry.unlink()
        await self.db.delete(row)
        await self._audit(
            actor,
            "file.delete",
            row.id,
            {"owner_id": owner, "path": relative, "kind": row.kind},
        )
        await self.db.commit()

    # -------------------------------------------------------------------- quota

    async def _quota_limit(self, owner_id: str) -> int:
        default = max(int(get_settings().user_storage_quota_mb), 0) * 1024 * 1024
        try:
            from app.modules.permission import quota as quota_module
        except Exception:  # noqa: BLE001 - optional extension
            return default
        resolver = getattr(quota_module, "effective_quota_bytes", None)
        if resolver is None:
            return default
        try:
            value = resolver(owner_id)
            if inspect.isawaitable(value):
                value = await value
        except TypeError:
            try:
                value = resolver(self.db, owner_id)
                if inspect.isawaitable(value):
                    value = await value
            except Exception:  # noqa: BLE001 - fall back to settings
                return default
        except Exception:  # noqa: BLE001 - fall back to settings
            return default
        try:
            limit = int(value)
        except (TypeError, ValueError):
            return default
        return limit if limit >= 0 else default

    async def quota(self, actor: UserContext) -> StorageQuotaOut:
        await self.ensure_owner(actor.user_id)
        file_bytes = await self.repo.sum_file_sizes(actor.user_id)
        artifact_bytes = await self.executions.sum_artifact_size(actor.user_id)
        used = file_bytes + artifact_bytes
        limit = await self._quota_limit(actor.user_id)
        return StorageQuotaOut(
            owner_id=actor.user_id,
            used_bytes=used,
            limit_bytes=limit,
            remaining_bytes=max(limit - used, 0),
            file_bytes=file_bytes,
            artifact_bytes=artifact_bytes,
        )

    # -------------------------------------------------------------------- ACLs

    async def _directory_or_404(
        self, actor: UserContext, directory_id: str, *, require_owner: bool
    ) -> FileMetadata:
        directory = await self.repo.get_entry_by_id(directory_id)
        if directory is None or directory.kind != KIND_DIR:
            raise NotFoundError("Directory not found")
        if require_owner and directory.owner_id != actor.user_id:
            raise PermissionDeniedError("Only the directory owner can manage permissions")
        return directory

    async def list_permissions(
        self, actor: UserContext, directory_id: str
    ) -> list[DirectoryPermissionOut]:
        await self._directory_or_404(actor, directory_id, require_owner=True)
        grants = await self.repo.list_directory_permissions(directory_id)
        return [DirectoryPermissionOut.model_validate(grant) for grant in grants]

    async def put_permission(
        self, actor: UserContext, directory_id: str, payload: DirectoryPermissionIn
    ) -> DirectoryPermissionOut:
        directory = await self._directory_or_404(
            actor, directory_id, require_owner=True
        )
        if payload.grantee_id == directory.owner_id:
            raise ValidationError("The owner already has full access")
        if not payload.allow and not payload.deny:
            raise ValidationError("At least one permission must be granted or denied")
        if await self.db.get(User, payload.grantee_id) is None:
            raise NotFoundError("Grantee not found")

        grant = await self.repo.get_permission(directory_id, payload.grantee_id)
        if grant is None:
            grant = DirectoryPermission(
                id=new_id(),
                directory_id=directory_id,
                owner_id=directory.owner_id,
                grantee_id=payload.grantee_id,
                allow=list(payload.allow),
                deny=list(payload.deny),
                inherit=payload.inherit,
            )
            self.db.add(grant)
        else:
            grant.allow = list(payload.allow)
            grant.deny = list(payload.deny)
            grant.inherit = payload.inherit
        await self.db.flush()
        await self._audit(
            actor,
            "file_permission.grant",
            directory_id,
            {
                "directory_id": directory_id,
                "owner_id": directory.owner_id,
                "grantee_id": grant.grantee_id,
                "allow": list(grant.allow),
                "deny": list(grant.deny),
                "inherit": grant.inherit,
            },
        )
        await self.db.commit()
        return DirectoryPermissionOut.model_validate(grant)

    async def revoke_permission(
        self, actor: UserContext, directory_id: str, grantee_id: str
    ) -> None:
        directory = await self._directory_or_404(
            actor, directory_id, require_owner=True
        )
        grant = await self.repo.get_permission(directory_id, grantee_id)
        if grant is None:
            raise NotFoundError("Permission not found")
        await self.repo.delete_permission(grant)
        await self._audit(
            actor,
            "file_permission.revoke",
            directory_id,
            {
                "directory_id": directory_id,
                "owner_id": directory.owner_id,
                "grantee_id": grantee_id,
            },
        )
        await self.db.commit()

    async def authorized_directories(
        self, actor: UserContext
    ) -> list[AuthorizedDirectoryOut]:
        result: list[AuthorizedDirectoryOut] = []
        for grant, directory in await self.repo.grants_for_grantee(actor.user_id):
            if grant.owner_id == actor.user_id or directory.kind != KIND_DIR:
                continue
            effective = await self._effective_permissions(
                grant.owner_id, directory.virtual_path, actor.user_id
            )
            if not effective:
                continue
            result.append(
                AuthorizedDirectoryOut(
                    directory_id=directory.id,
                    owner_id=grant.owner_id,
                    path=directory.virtual_path,
                    name=directory.name,
                    allow=list(grant.allow),
                    deny=list(grant.deny),
                    inherit=grant.inherit,
                    permissions=sorted(effective),
                    created_at=grant.created_at,
                )
            )
        return result


__all__ = ["FilesService"]
