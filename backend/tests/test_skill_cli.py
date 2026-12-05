from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import yaml


def _run_cli(env: dict[str, str], *args: str) -> list | dict:
    result = subprocess.run(
        [sys.executable, "-m", "app.cli", *args],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"
    return json.loads(result.stdout)


def _write_skill(package: Path, version: str, body: str) -> None:
    package.mkdir(parents=True, exist_ok=True)
    front = {
        "name": "data-cli-skill",
        "version": version,
        "description": "CLI data test skill",
    }
    (package / "SKILL.md").write_text(
        "---\n" + yaml.safe_dump(front, sort_keys=False) + "---\n\n" + body,
        encoding="utf-8",
    )


def test_skill_cli_persists_add_update_and_rollback(tmp_path: Path) -> None:
    package = tmp_path / "packages" / "data-cli-skill"
    _write_skill(package, "1.0.0", "v1 body")
    env = {
        **os.environ,
        "APP_DATABASE_URL": f"sqlite+aiosqlite:///{tmp_path}/cli.db",
        "APP_STORAGE_DIR": str(tmp_path / "files"),
        "APP_SKILL_ROOT": str(tmp_path / "skills"),
        "APP_ENV": "test",
        "APP_AUTO_CREATE_TABLES": "true",
        "APP_SKILL_AUTO_SEED": "false",
        "APP_SKILL_AUTO_MIGRATE": "false",
    }

    preview = _run_cli(env, "skills", "preview", str(package))
    assert preview[0]["name"] == "data-cli-skill"
    assert preview[0]["declared_version"] == "1.0.0"

    installed = _run_cli(env, "skills", "add", str(package), "--enable")
    assert installed[0]["current_version"] == 1
    assert installed[0]["enabled"] is True
    assert installed[0]["source"] == "imported"

    listed = _run_cli(env, "skills", "list")
    assert len(listed) == 1
    assert listed[0]["name"] == "data-cli-skill"

    database = tmp_path / "cli.db"
    with sqlite3.connect(database) as connection:
        rows = connection.execute(
            "select version, content from skill_versions order by version"
        ).fetchall()
    assert rows == [(1, "v1 body")]

    _write_skill(package, "2.0.0", "v2 body")
    updated = _run_cli(env, "skills", "update", "data-cli-skill")
    assert updated["current_version"] == 2
    assert updated["version"] == "2.0.0"

    with sqlite3.connect(database) as connection:
        rows = connection.execute(
            "select version, content from skill_versions order by version"
        ).fetchall()
    assert rows == [(1, "v1 body"), (2, "v2 body")]

    rolled_back = _run_cli(env, "skills", "rollback", "data-cli-skill", "1")
    assert rolled_back["current_version"] == 1
    assert rolled_back["version"] == "1.0.0"
    assert rolled_back["content_hash"] == installed[0]["content_hash"]
