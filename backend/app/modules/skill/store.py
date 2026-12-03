"""Managed skill package storage.

The managed root is the only runtime location for skill files. Packages are
immutable per version: ``<root>/<source>/<scope-id>/<skill-id>/v<version>/``.
Installers stage content first, verify a content hash, then publish with an
atomic rename. This module never imports or executes package content.
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import shutil
import tarfile
import tempfile
import zipfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from app.core.config import get_settings
from app.modules.skill.exceptions import SkillDefinitionError
from app.modules.skill.loader import SKILL_FILENAME

SAFE_COMPONENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
SAFE_RELATIVE = re.compile(r"^[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*$")
IGNORED_DIRS = {
    ".git",
    ".hg",
    ".svn",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    ".venv",
    "node_modules",
}
IGNORED_FILES = {".DS_Store", "Thumbs.db"}
SOURCES = {"builtin", "imported", "learned"}
REFERENCE_PREFIXES = ("references", "assets", "scripts")


def default_skill_root() -> Path:
    settings = get_settings()
    raw = settings.skill_root or settings.skill_scan_root or "./data/skills"
    return Path(raw).expanduser().resolve()


def default_builtin_dir() -> Path:
    settings = get_settings()
    if settings.skill_builtin_dir:
        configured = Path(settings.skill_builtin_dir).expanduser().resolve()
        return configured
    here = Path(__file__).resolve()
    # Host: <repo>/backend/app/modules/skill/store.py -> <repo>/builtin_skills
    # Image: /app/app/modules/skill/store.py -> /app/builtin_skills
    for parent in here.parents:
        candidate = parent / "builtin_skills"
        if candidate.is_dir():
            return candidate
    return (here.parents[3] / "builtin_skills").resolve()


def legacy_scan_roots() -> list[Path]:
    settings = get_settings()
    roots = [Path(item).expanduser().resolve() for item in settings.skill_legacy_scan_roots]
    if settings.skill_scan_root:
        roots.append(Path(settings.skill_scan_root).expanduser().resolve())
    here = Path(__file__).resolve()
    for parent in here.parents:
        backend = parent / "backend"
        if (backend / "app").is_dir():
            roots.append(backend / "app" / "domain_plugins")
        extension = parent / "extensions" / "postgraduate" / "agents"
        if extension.is_dir():
            roots.append(extension)
        if (parent / "app").is_dir():
            roots.append(parent / "app" / "domain_plugins")
        mounted = parent / "extensions" / "postgraduate" / "agents"
        if mounted.is_dir() and mounted not in roots:
            roots.append(mounted)
    return list(dict.fromkeys(path.resolve() for path in roots if path.exists()))


def safe_component(value: str, *, what: str) -> str:
    if not SAFE_COMPONENT.match(value):
        raise SkillDefinitionError(f"Unsafe {what} path component: {value!r}")
    return value


def validate_relative_path(value: str) -> str:
    if value.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", value):
        raise SkillDefinitionError(f"Absolute skill package path is not allowed: {value!r}")
    normalized = value.replace("\\", "/").strip("/")
    if not normalized or not SAFE_RELATIVE.match(normalized):
        raise SkillDefinitionError(f"Unsafe skill package path: {value!r}")
    if ".." in normalized.split("/"):
        raise SkillDefinitionError(f"Unsafe skill package path: {value!r}")
    return normalized


def hash_files(files: Iterable[tuple[str, bytes]]) -> str:
    digest = hashlib.sha256()
    for relative, data in sorted(files, key=lambda item: item[0]):
        digest.update(relative.encode())
        digest.update(b"\0")
        digest.update(hashlib.sha256(data).hexdigest().encode("ascii"))
        digest.update(b"\n")
    return digest.hexdigest()


def read_package_files(source: Path, *, max_bytes: int | None = None) -> list[tuple[str, bytes]]:
    """Read a package into memory after rejecting symlinks and unsafe paths."""

    source = Path(source).resolve()
    if not source.is_dir():
        raise SkillDefinitionError(f"Skill package is not a directory: {source}")
    limit = max_bytes if max_bytes is not None else get_settings().skill_package_max_mb * 1024 * 1024
    files: list[tuple[str, bytes]] = []
    total = 0
    for directory, dirnames, filenames in os.walk(source, followlinks=False):
        current = Path(directory)
        dirnames[:] = sorted(
            name for name in dirnames if name not in IGNORED_DIRS and not name.startswith(".")
        )
        for name in dirnames:
            candidate = current / name
            if candidate.is_symlink():
                raise SkillDefinitionError(f"Symlinks are not allowed in skill packages: {candidate}")
        for filename in sorted(filenames):
            if filename in IGNORED_FILES or filename.startswith("."):
                continue
            candidate = current / filename
            if candidate.is_symlink():
                raise SkillDefinitionError(f"Symlinks are not allowed in skill packages: {candidate}")
            if not candidate.is_file():
                raise SkillDefinitionError(f"Unsupported file type in skill package: {candidate}")
            relative = validate_relative_path(candidate.relative_to(source).as_posix())
            data = candidate.read_bytes()
            total += len(data)
            if total > limit:
                raise SkillDefinitionError(
                    f"Skill package {source} exceeds the {limit // (1024 * 1024)} MB limit"
                )
            files.append((relative, data))
    if not files:
        raise SkillDefinitionError(f"Skill package is empty: {source}")
    return files


def package_has_skill(files: Iterable[tuple[str, bytes]]) -> bool:
    return any(relative == SKILL_FILENAME for relative, _ in files)


def strip_single_root(path: Path) -> Path:
    """Return the single top-level directory of an archive extraction root."""

    path = Path(path)
    entries = [entry for entry in path.iterdir() if entry.name != "__MACOSX"] if path.is_dir() else []
    if len(entries) == 1 and entries[0].is_dir():
        return entries[0]
    return path


def extract_archive(
    data: bytes, name: str, target: Path, *, skip_symlinks: bool = False
) -> None:
    """Safely extract a zip/tar.gz into *target* with size/count limits.

    ``skip_symlinks`` is used for trusted provider archives (GitHub often
    contains repo-level symlinks); user ZIP uploads stay strict.
    """

    settings = get_settings()
    max_bytes = settings.skill_package_max_mb * 1024 * 1024
    max_files = settings.skill_max_files
    lower = name.lower()
    if lower.endswith(".zip"):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                members = archive.infolist()
                if len(members) > max_files:
                    raise SkillDefinitionError("Skill archive contains too many files")
                total = 0
                for member in members:
                    if member.is_dir():
                        continue
                    mode = (member.external_attr >> 16) & 0o170000
                    if mode == 0o120000:
                        if skip_symlinks:
                            continue
                        raise SkillDefinitionError(
                            f"Symlinks are not allowed in skill archives: {member.filename}"
                        )
                    relative = validate_relative_path(member.filename)
                    if member.file_size > max_bytes:
                        raise SkillDefinitionError(f"Archive member too large: {relative}")
                    total += member.file_size
                    if total > max_bytes:
                        raise SkillDefinitionError(
                            f"Skill archive exceeds the {settings.skill_package_max_mb} MB limit"
                        )
                    destination = target / relative
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    destination.write_bytes(archive.read(member))
            return
        except zipfile.BadZipFile as exc:
            raise SkillDefinitionError(f"Invalid skill zip archive: {exc}") from exc
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
            members = archive.getmembers()
            if len(members) > max_files:
                raise SkillDefinitionError("Skill archive contains too many files")
            total = 0
            for member in members:
                if member.isdir():
                    continue
                if member.issym() or member.islnk():
                    if skip_symlinks:
                        continue
                    raise SkillDefinitionError(
                        f"Archive member {member.name!r} is not a regular file"
                    )
                if not member.isfile():
                    raise SkillDefinitionError(
                        f"Archive member {member.name!r} is not a regular file"
                    )
                relative = validate_relative_path(member.name)
                if member.size > max_bytes:
                    raise SkillDefinitionError(f"Archive member too large: {relative}")
                total += member.size
                if total > max_bytes:
                    raise SkillDefinitionError(
                        f"Skill archive exceeds the {settings.skill_package_max_mb} MB limit"
                    )
                extracted = archive.extractfile(member)
                if extracted is None:
                    raise SkillDefinitionError(f"Cannot read archive member: {relative}")
                destination = target / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(extracted.read())
    except tarfile.TarError as exc:
        raise SkillDefinitionError(f"Invalid skill archive: {exc}") from exc


@dataclass(frozen=True)
class StoredPackage:
    relative_path: str
    content_hash: str
    files: int


class SkillStore:
    """Filesystem side of the unified skill repository."""

    def __init__(self, root: Path | None = None) -> None:
        self.root = Path(root).resolve() if root is not None else default_skill_root()

    def ensure_layout(self) -> None:
        for source in SOURCES:
            (self.root / source).mkdir(parents=True, exist_ok=True)
        (self.root / "staging").mkdir(parents=True, exist_ok=True)

    def package_relative(self, source: str, scope_id: str, skill_id: str, version: int) -> str:
        if source not in SOURCES:
            raise SkillDefinitionError(f"Unknown skill source: {source!r}")
        scope = safe_component(scope_id.replace(":", "-"), what="scope")
        skill = safe_component(skill_id, what="skill id")
        return f"{source}/{scope}/{skill}/v{int(version)}"

    def resolve(self, relative_path: str) -> Path:
        relative = validate_relative_path(relative_path)
        target = (self.root / relative).resolve()
        if target != self.root and self.root not in target.parents:
            raise SkillDefinitionError(f"Skill path escapes the managed root: {relative_path!r}")
        return target

    def staging_path(self) -> Path:
        self.ensure_layout()
        return Path(tempfile.mkdtemp(prefix="skill-", dir=self.root / "staging"))

    def write_package(self, files: list[tuple[str, bytes]], relative_path: str) -> StoredPackage:
        """Atomically publish an immutable package directory."""

        self.ensure_layout()
        relative = validate_relative_path(relative_path)
        target = self.resolve(relative)
        if target.exists():
            existing = read_package_files(target)
            if hash_files(existing) == hash_files(files):
                return StoredPackage(relative, hash_files(files), len(files))
            raise SkillDefinitionError(
                f"Immutable skill version already exists with different content: {relative}"
            )
        target.parent.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix="publish-", dir=self.root / "staging"))
        try:
            for item_relative, data in files:
                destination = staging / item_relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(data)
            written = read_package_files(staging)
            content_hash = hash_files(written)
            if content_hash != hash_files(files):
                raise SkillDefinitionError("Skill package checksum mismatch while publishing")
            if target.exists():
                raise SkillDefinitionError(f"Skill version appeared concurrently: {relative}")
            os.replace(staging, target)
        finally:
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)
        return StoredPackage(relative, content_hash, len(files))

    def read(self, relative_path: str) -> list[tuple[str, bytes]]:
        return read_package_files(self.resolve(relative_path))

    def reference_files(self, package_path: str) -> list[str]:
        target = self.resolve(package_path)
        if not target.is_dir():
            return []
        found: list[str] = []
        for prefix in REFERENCE_PREFIXES:
            base = target / prefix
            if not base.is_dir():
                continue
            for path in sorted(base.rglob("*")):
                if path.is_file() and not path.is_symlink():
                    found.append(path.relative_to(target).as_posix())
        return found

    def read_reference(self, package_path: str, relative_path: str) -> bytes:
        relative = validate_relative_path(relative_path)
        if not relative.startswith(tuple(f"{prefix}/" for prefix in REFERENCE_PREFIXES)):
            raise SkillDefinitionError(
                "Only references/, assets/ and scripts/ files may be read on demand"
            )
        target = self.resolve(f"{package_path}/{relative}")
        if not target.is_file():
            raise SkillDefinitionError(f"Skill resource not found: {relative}")
        settings = get_settings()
        if target.stat().st_size > settings.skill_reference_max_kb * 1024:
            raise SkillDefinitionError(
                f"Skill resource exceeds {settings.skill_reference_max_kb} KB: {relative}"
            )
        return target.read_bytes()

    def reconstruct_skill_md(self, snapshot: dict, content: str) -> bytes:
        import yaml

        front = {
            "name": snapshot.get("name"),
            "version": snapshot.get("version"),
            "description": snapshot.get("description", ""),
            "inputs": snapshot.get("inputs", []),
            "outputs": snapshot.get("outputs", []),
            "required_tools": snapshot.get("required_tools", []),
            "required_permissions": snapshot.get("required_permissions", []),
            "metadata": snapshot.get("metadata", {}),
        }
        front = {key: value for key, value in front.items() if value not in (None, "", [])}
        payload = yaml.safe_dump(front, sort_keys=False, allow_unicode=True)
        return f"---\n{payload}---\n\n{content.strip()}\n".encode()

    def write_generated_version(
        self, relative_path: str, snapshot: dict, content: str
    ) -> StoredPackage:
        files = [(SKILL_FILENAME, self.reconstruct_skill_md(snapshot, content))]
        return self.write_package(files, relative_path)

    def remove(self, relative_path: str) -> None:
        target = self.resolve(relative_path)
        if target.is_dir():
            shutil.rmtree(target, ignore_errors=True)
