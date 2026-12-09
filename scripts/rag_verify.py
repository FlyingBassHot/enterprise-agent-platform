#!/usr/bin/env python3
"""Read-only deployment inspection plus repeatable migration/backup drills.

Every mutating step happens on copies below ``--workdir`` (or a fresh temporary
directory). The source database is opened read-only and its SHA-256 is compared
before and after; any drift aborts the drill.

Run with the backend virtualenv so Alembic and the backend scripts import:

    backend/.venv/bin/python scripts/rag_verify.py all \
        --db data/platform.db --storage-dir data/files

Subcommands:

    inspect          read-only schema revision, integrity, row counts
    migrate-drill    copy -> alembic upgrade head (optional downgrade -1) ->
                     integrity + row-count comparison
    backup-drill     copy -> backup archive -> restore into workdir ->
                     manifest/digest/count verification
    all              all three, one JSON document

Exit code 0 only when every executed check passed; warnings do not fail.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

# Tables whose row counts must survive migration and backup/restore. Missing
# tables are reported as absent (a fresh database legitimately lacks them).
DATA_TABLES = (
    "users",
    "agents",
    "conversations",
    "agent_executions",
    "messages",
    "knowledge_bases",
    "documents",
    "document_versions",
    "document_chunks",
    "user_memories",
    "artifacts",
    "audit_logs",
    "jobs",
)


def utc_now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def sha256_file(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def sqlite_path(url: str) -> Path:
    """Resolve the on-disk path from a SQLite SQLAlchemy URL (read-only use)."""
    if not url.startswith("sqlite+aiosqlite:///"):
        raise SystemExit(f"only sqlite+aiosqlite:/// URLs are supported, got {url!r}")
    raw = url.split("///", 1)[1]
    if not raw or raw == ":memory:":
        raise SystemExit(f"database URL {url!r} has no on-disk file")
    return Path(raw).expanduser().resolve()


def connect_readonly(path: Path) -> sqlite3.Connection:
    if not path.is_file():
        raise SystemExit(f"database file not found: {path}")
    connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
    connection.execute("PRAGMA busy_timeout=5000")
    return connection


def scalar(connection: sqlite3.Connection, sql: str, default: Any = None) -> Any:
    try:
        row = connection.execute(sql).fetchone()
        return row[0] if row else default
    except sqlite3.Error:
        return default


def schema_revision(path: Path) -> str | None:
    connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
    try:
        return scalar(connection, "SELECT version_num FROM alembic_version LIMIT 1")
    finally:
        connection.close()


def table_names(connection: sqlite3.Connection) -> list[str]:
    rows = connection.execute(
        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
    ).fetchall()
    return [row[0] for row in rows]


def data_counts(connection: sqlite3.Connection) -> dict[str, int | None]:
    names = set(table_names(connection))
    counts: dict[str, int | None] = {}
    for table in DATA_TABLES:
        if table not in names:
            counts[table] = None
            continue
        counts[table] = scalar(connection, f'SELECT COUNT(*) FROM "{table}"')
    return counts


def storage_manifest(storage: Path | None) -> dict[str, str]:
    """Relative path -> SHA-256 for every regular file below ``storage``."""

    if storage is None or not storage.exists():
        return {}
    return {
        path.relative_to(storage).as_posix(): sha256_file(path)
        for path in sorted(storage.rglob("*"))
        if path.is_file() and not path.is_symlink()
    }


def storage_summary(storage: Path | None) -> dict[str, Any] | None:
    if storage is None:
        return None
    summary: dict[str, Any] = {"path": str(storage), "exists": storage.exists()}
    if not storage.exists():
        return summary
    files = [p for p in storage.rglob("*") if p.is_file() and not p.is_symlink()]
    summary["file_count"] = len(files)
    summary["total_bytes"] = sum(p.stat().st_size for p in files)
    return summary


def inspect_database(database: Path, storage: Path | None = None) -> dict[str, Any]:
    connection = connect_readonly(database)
    try:
        return {
            "path": str(database),
            "bytes": database.stat().st_size,
            "sha256": sha256_file(database),
            "schema_revision": scalar(connection, "SELECT version_num FROM alembic_version"),
            "quick_check": scalar(connection, "PRAGMA quick_check"),
            "journal_mode": scalar(connection, "PRAGMA journal_mode"),
            "table_count": len(table_names(connection)),
            "counts": data_counts(connection),
            "storage": storage_summary(storage),
        }
    finally:
        connection.close()


def alembic(
    backend: Path,
    action: str,
    *,
    database_url: str,
    timeout: int = 300,
    extra: tuple[str, ...] = (),
) -> dict[str, Any]:
    python = backend / ".venv" / "bin" / "python"
    executable = str(python) if python.exists() else sys.executable
    config = backend / "alembic.ini"
    env = dict(os.environ)
    env.update(
        {
            "APP_DATABASE_URL": database_url,
            "APP_AUTO_CREATE_TABLES": "false",
            "APP_SKILL_AUTO_MIGRATE": "false",
            "APP_ENV": "test",
        }
    )
    command = [executable, "-m", "alembic", "-c", str(config), action, *extra]
    completed = subprocess.run(
        command,
        cwd=backend,
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    return {
        "action": action,
        "returncode": completed.returncode,
        "ok": completed.returncode == 0,
        "stdout": completed.stdout.strip()[-4000:],
        "stderr": completed.stderr.strip()[-4000:],
    }


def current_heads(backend: Path) -> list[str]:
    python = backend / ".venv" / "bin" / "python"
    executable = str(python) if python.exists() else sys.executable
    completed = subprocess.run(
        [executable, "-m", "alembic", "-c", str(backend / "alembic.ini"), "heads"],
        cwd=backend,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
        env={**os.environ, "APP_ENV": "test"},
    )
    heads: list[str] = []
    for line in completed.stdout.splitlines():
        token = line.split()[0] if line.split() else ""
        if token and token not in {"Rev:", "Current"}:
            heads.append(token)
    return heads


def copy_database(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(f"{source.as_uri()}?mode=ro", uri=True)
    try:
        dst = sqlite3.connect(destination)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    os.chmod(destination, 0o600)


def compare_counts(before: dict[str, int | None], after: dict[str, int | None]) -> dict[str, Any]:
    changed = {
        table: [before[table], after[table]]
        for table in DATA_TABLES
        if before.get(table) != after.get(table)
    }
    # Any table that had rows before and now has fewer rows is a data-loss signal.
    loss = [
        table
        for table in DATA_TABLES
        if isinstance(before.get(table), int)
        and before[table] > 0
        and (after.get(table) is None or after[table] < before[table])
    ]
    return {"changed": changed, "data_loss": loss}


def migrate_drill(
    source: Path,
    backend: Path,
    workdir: Path,
    *,
    downgrade: bool = True,
) -> dict[str, Any]:
    result: dict[str, Any] = {"ok": True, "warnings": [], "source": str(source)}
    source_digest = sha256_file(source)
    copy = workdir / "migrate" / "source-copy.db"
    copy_database(source, copy)

    before = inspect_database(copy)
    url = f"sqlite+aiosqlite:///{copy}"
    heads = current_heads(backend)
    result["heads"] = heads
    result["before_revision"] = before["schema_revision"]
    result["before_counts"] = before["counts"]

    upgrade = alembic(backend, "upgrade", database_url=url, extra=("head",))
    result["upgrade"] = upgrade
    if not upgrade["ok"]:
        result["ok"] = False

    steps = [upgrade]
    if downgrade:
        down = alembic(backend, "downgrade", database_url=url, extra=("-1",))
        result["downgrade"] = down
        steps.append(down)
        result["downgrade_ok"] = down["ok"]
        if not down["ok"]:
            # Rollback capability is part of the acceptance criteria; a failed
            # downgrade probe fails the drill, it is not just a warning.
            result["ok"] = False
            result["warnings"].append("downgrade -1 failed; see downgrade.stderr")
        else:
            again = alembic(backend, "upgrade", database_url=url, extra=("head",))
            result["reupgrade"] = again
            steps.append(again)
            if not again["ok"]:
                result["ok"] = False

    after = inspect_database(copy)
    result["after_revision"] = after["schema_revision"]
    result["after_quick_check"] = after["quick_check"]
    result["after_counts"] = after["counts"]
    comparison = compare_counts(before["counts"], after["counts"])
    result["count_comparison"] = comparison
    if comparison["data_loss"]:
        result["ok"] = False
    if after["quick_check"] != "ok":
        result["ok"] = False
    if heads and after["schema_revision"] not in heads:
        result["ok"] = False
        result["warnings"].append(
            f"copy revision {after['schema_revision']!r} is not a declared head {heads}"
        )
    result["source_unchanged"] = sha256_file(source) == source_digest
    if not result["source_unchanged"]:
        result["ok"] = False
    result["steps"] = steps
    return result


def backup_drill(
    source: Path,
    storage: Path | None,
    workdir: Path,
    *,
    database_url: str | None = None,
) -> dict[str, Any]:
    from scripts.backup import BackupError, create_backup
    from scripts.restore import RestoreError, restore_archive

    result: dict[str, Any] = {"ok": True, "warnings": [], "source": str(source)}
    source_digest = sha256_file(source)
    url = database_url or f"sqlite+aiosqlite:///{source}"
    empty_storage = workdir / "empty-storage"
    storage_dir = storage if storage and storage.exists() else empty_storage
    if not (storage and storage.exists()):
        empty_storage.mkdir(parents=True, exist_ok=True)
        result["warnings"].append("storage directory missing; drill used an empty directory")

    archive = workdir / "backup" / "deployment-backup.tar.gz"
    try:
        summary = create_backup(
            output=archive,
            database_url=url,
            storage_dir=storage_dir,
            force=True,
        )
    except (BackupError, OSError) as error:
        result.update(ok=False, error=f"backup failed: {error}")
        return result
    result["backup"] = summary

    restored = workdir / "restore" / "restored"
    try:
        restored_summary = restore_archive(archive=archive, data_dir=restored)
    except (RestoreError, OSError) as error:
        result.update(ok=False, error=f"restore failed: {error}")
        return result
    result["restore"] = restored_summary

    restored_db = Path(restored_summary["database"])
    restored_db.chmod(0o600)
    restored_info = inspect_database(restored_db)
    result["restored"] = restored_info

    baseline = inspect_database(source)
    comparison = compare_counts(baseline["counts"], restored_info["counts"])
    result["count_comparison"] = comparison
    if comparison["data_loss"]:
        result["ok"] = False
    if restored_info["quick_check"] != "ok":
        result["ok"] = False
    expected = (summary.get("database") or {}).get("sha256")
    actual = sha256_file(restored_db)
    result["database_digest_match"] = expected == actual
    if expected != actual:
        result["ok"] = False

    manifest_storage = summary.get("storage") or {}
    restored_storage = restored / "files"
    restored_files = (
        [p for p in restored_storage.rglob("*") if p.is_file()]
        if restored_storage.exists()
        else []
    )
    result["storage_file_count"] = len(restored_files)
    expected_files = storage_manifest(storage_dir)
    restored_digests = storage_manifest(restored_storage)
    result["storage_hashes_match"] = expected_files == restored_digests
    result["storage_files_checked"] = len(expected_files)
    if manifest_storage.get("file_count", 0) != result["storage_file_count"]:
        result["ok"] = False
        result["warnings"].append("restored storage file count differs from manifest")
    if not result["storage_hashes_match"]:
        result["ok"] = False
        differing = sorted(
            path
            for path in set(expected_files) | set(restored_digests)
            if expected_files.get(path) != restored_digests.get(path)
        )
        result["warnings"].append(
            f"restored storage hashes differ for {len(differing)} file(s): {differing[:5]}"
        )
    result["source_unchanged"] = sha256_file(source) == source_digest
    if not result["source_unchanged"]:
        result["ok"] = False
    return result


def _inside(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
    except ValueError:
        return False
    return True


def guard_paths(
    database: Path,
    storage: Path | None,
    workdir: Path,
    json_out: Path | None,
) -> None:
    """Refuse layouts where a drill could touch the source or its storage."""

    resolved_db = database.resolve()
    resolved_work = workdir.resolve()
    if resolved_work == resolved_db:
        raise SystemExit(f"workdir must not be the source database: {workdir}")
    if _inside(resolved_db, resolved_work):
        raise SystemExit(
            f"source database {database} must not live inside workdir {workdir}"
        )
    if storage is not None:
        resolved_storage = storage.resolve()
        if resolved_work == resolved_storage or _inside(resolved_work, resolved_storage):
            raise SystemExit(f"workdir must not be inside source storage: {workdir}")
        if _inside(resolved_storage, resolved_work):
            raise SystemExit(
                f"source storage {storage} must not live inside workdir {workdir}"
            )
    if json_out is not None:
        resolved_json = json_out.resolve()
        if resolved_json == resolved_db:
            raise SystemExit("--json-out must not overwrite the source database")
        if storage is not None and _inside(resolved_json, storage.resolve()):
            raise SystemExit("--json-out must not be written inside source storage")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "command",
        choices=("inspect", "migrate-drill", "backup-drill", "all"),
        nargs="?",
        default="inspect",
    )
    parser.add_argument("--db", required=True, help="path to the SQLite database")
    parser.add_argument("--storage-dir", default=None, help="APP_STORAGE_DIR to summarize")
    parser.add_argument("--backend-dir", default=str(BACKEND), help="backend directory (alembic)")
    parser.add_argument("--workdir", default=None, help="drill workdir (default: mkdtemp)")
    parser.add_argument(
        "--no-downgrade",
        action="store_true",
        help="skip the downgrade -1 / re-upgrade rollback probe",
    )
    parser.add_argument("--json-out", default=None, help="write the JSON evidence here")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    database = Path(args.db).expanduser().resolve()
    storage = Path(args.storage_dir).expanduser().resolve() if args.storage_dir else None
    backend = Path(args.backend_dir).expanduser().resolve()

    evidence: dict[str, Any] = {"generated_at": utc_now(), "command": args.command}
    workdir = Path(args.workdir).expanduser().resolve() if args.workdir else Path(
        tempfile.mkdtemp(prefix="rag-verify-")
    )
    json_out = Path(args.json_out).expanduser().resolve() if args.json_out else None
    guard_paths(database, storage, workdir, json_out)
    workdir.mkdir(parents=True, exist_ok=True)
    evidence["workdir"] = str(workdir)

    if args.command in {"inspect", "all"}:
        evidence["inspect"] = inspect_database(database, storage)
    if args.command in {"migrate-drill", "all"}:
        evidence["migrate_drill"] = migrate_drill(
            database, backend, workdir, downgrade=not args.no_downgrade
        )
    if args.command in {"backup-drill", "all"}:
        evidence["backup_drill"] = backup_drill(database, storage, workdir)

    checks = [
        section
        for key, section in evidence.items()
        if isinstance(section, dict) and "ok" in section
    ]
    evidence["ok"] = all(section["ok"] for section in checks)
    payload = json.dumps(evidence, ensure_ascii=False, indent=2, default=str)
    print(payload)
    if json_out is not None:
        json_out.parent.mkdir(parents=True, exist_ok=True)
        json_out.write_text(payload + "\n", encoding="utf-8")
    return 0 if evidence["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
