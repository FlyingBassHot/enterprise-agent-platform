from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import CheckConstraint

from app.modules.memory.models import MEMORY_SCOPE_CHECK, UserMemory, UserMemorySettings

BACKEND_ROOT = Path(__file__).resolve().parents[1]
PREVIOUS = "f7c1a2b3d4e5"
SCOPE_REVISION = "e4f5a6b7c8d9"

LEGACY_ROWS = [
    ("memory-legacy", "user-1", None, "fact", "legacy content", "fp-legacy", "conv-legacy", 0.9),
    (
        "memory-agent",
        "user-1",
        "agent-7",
        "preference",
        "agent content",
        "fp-agent",
        "conv-7",
        0.4,
    ),
    ("memory-other", "user-2", None, "goal", "other content", "fp-other", None, 0.6),
]

INSERT_MEMORY = """
insert into user_memories (
    id, user_id, agent_id, kind, content, fingerprint, conversation_id, confidence,
    scope, workspace_id, source_agent_id, source_session_id, status, importance,
    summary, revision, scope_key
) values (
    :id, :user_id, :agent_id, :kind, :content, :fingerprint, :conversation_id, :confidence,
    :scope, :workspace_id, :source_agent_id, :source_session_id, :status, :importance,
    :summary, :revision, :scope_key
)
"""


def _alembic(db_path: Path, *args: str) -> None:
    env = {
        **os.environ,
        "APP_DATABASE_URL": f"sqlite+aiosqlite:///{db_path}",
        "APP_AUTO_CREATE_TABLES": "false",
    }
    result = subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=BACKEND_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=240,
        check=False,
    )
    assert result.returncode == 0, (
        f"alembic {' '.join(args)} failed:\n{result.stdout}\n{result.stderr}"
    )


def _columns(connection: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in connection.execute(f"pragma table_info({table})")}


def _index_names(connection: sqlite3.Connection, table: str) -> set[str]:
    return {
        row[1]
        for row in connection.execute(f"pragma index_list({table})")
        if row[1] is not None
    }


def _seed_previous(db_path: Path) -> None:
    _alembic(db_path, "upgrade", PREVIOUS)
    with sqlite3.connect(db_path) as connection:
        connection.executemany(
            """
            insert into user_memories (
                id, user_id, agent_id, kind, content, fingerprint,
                conversation_id, confidence
            ) values (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            LEGACY_ROWS,
        )


def _memory(**overrides: object) -> dict[str, object]:
    values: dict[str, object] = {
        "id": "check-memory",
        "user_id": "user-check",
        "agent_id": None,
        "kind": "fact",
        "content": "check content",
        "fingerprint": "fp-check",
        "conversation_id": None,
        "confidence": 0.5,
        "scope": "agent",
        "workspace_id": None,
        "source_agent_id": None,
        "source_session_id": None,
        "status": "active",
        "importance": 0.5,
        "summary": None,
        "revision": 1,
        "scope_key": "agent:legacy",
    }
    values.update(overrides)
    return values


@pytest.fixture(scope="module")
def upgraded_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    db_path = tmp_path_factory.mktemp("memory-scope") / "platform.db"
    _seed_previous(db_path)
    _alembic(db_path, "upgrade", SCOPE_REVISION)
    return db_path


@pytest.mark.timeout(240)
def test_upgrade_backfills_legacy_rows(upgraded_db: Path) -> None:
    with sqlite3.connect(upgraded_db) as connection:
        connection.row_factory = sqlite3.Row
        rows = {
            row["id"]: row for row in connection.execute("select * from user_memories")
        }

    legacy = rows["memory-legacy"]
    assert legacy["content"] == "legacy content"
    assert legacy["scope"] == "agent"
    assert legacy["scope_key"] == "agent:legacy"
    assert legacy["source_agent_id"] is None
    assert legacy["source_session_id"] == "conv-legacy"
    assert legacy["status"] == "active"
    assert legacy["importance"] == 0.9
    assert legacy["revision"] == 1
    assert legacy["workspace_id"] is None

    scoped = rows["memory-agent"]
    assert scoped["scope"] == "agent"
    assert scoped["scope_key"] == "agent:agent-7"
    assert scoped["source_agent_id"] == "agent-7"
    assert scoped["source_session_id"] == "conv-7"
    assert scoped["importance"] == 0.4

    other = rows["memory-other"]
    assert other["scope"] == "agent"
    assert other["scope_key"] == "agent:legacy"
    assert other["source_session_id"] is None
    assert other["importance"] == 0.6

    assert _index_names_for_test(upgraded_db) >= {
        "uq_user_memory_scope_fingerprint",
        "ix_user_memories_user_scope_agent",
        "ix_user_memories_user_scope_workspace",
    }
    assert "uq_user_memory_agent_fingerprint" not in _index_names_for_test(upgraded_db)

    with sqlite3.connect(upgraded_db) as connection:
        connection.execute("insert into user_memory_settings (user_id) values ('settings-user')")
        settings = connection.execute(
            "select share_user, share_workspace, read_enabled, write_enabled "
            "from user_memory_settings where user_id = 'settings-user'"
        ).fetchone()
        assert settings == (0, 0, 1, 1)
        assert _columns(connection, "user_memory_settings") >= {
            "share_user",
            "share_workspace",
            "read_enabled",
            "write_enabled",
        }


def _index_names_for_test(db_path: Path) -> set[str]:
    with sqlite3.connect(db_path) as connection:
        return _index_names(connection, "user_memories")


@pytest.mark.timeout(240)
def test_unique_index_and_scope_checks(upgraded_db: Path) -> None:
    with sqlite3.connect(upgraded_db) as connection:
        # A second row may reuse the fingerprint in a different scope_key.
        connection.execute(INSERT_MEMORY, _memory(id="same-fp-user", scope="user", scope_key="user"))
        connection.execute(
            INSERT_MEMORY,
            _memory(
                id="workspace-row",
                scope="workspace",
                workspace_id="ws-1",
                scope_key="workspace:ws-1",
            ),
        )
        # Agent scope with a NULL agent_id stays allowed for legacy rows.
        connection.execute(INSERT_MEMORY, _memory(id="agent-no-id", user_id="user-null-agent"))

        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                INSERT_MEMORY,
                _memory(
                    id="duplicate-scope-key",
                    user_id="user-1",
                    fingerprint="fp-legacy",
                    scope_key="agent:legacy",
                ),
            )

        invalid_scope_cases = [
            _memory(id="bad-scope", scope="global"),
            _memory(id="user-with-agent", scope="user", agent_id="agent-9", scope_key="user"),
            _memory(
                id="workspace-without-id",
                scope="workspace",
                scope_key="workspace:missing",
            ),
            _memory(
                id="workspace-with-agent",
                scope="workspace",
                workspace_id="ws-2",
                agent_id="agent-9",
                scope_key="workspace:ws-2",
            ),
            _memory(
                id="agent-with-workspace",
                scope="agent",
                workspace_id="ws-3",
                scope_key="agent:with-workspace",
            ),
        ]
        for case in invalid_scope_cases:
            with pytest.raises(sqlite3.IntegrityError):
                connection.execute(INSERT_MEMORY, case)


@pytest.mark.timeout(240)
def test_downgrade_restores_previous_schema_and_reupgrades(tmp_path: Path) -> None:
    db_path = tmp_path / "downgrade.db"
    _seed_previous(db_path)
    _alembic(db_path, "upgrade", SCOPE_REVISION)
    _alembic(db_path, "downgrade", PREVIOUS)

    with sqlite3.connect(db_path) as connection:
        memory_columns = _columns(connection, "user_memories")
        assert {
            "scope",
            "scope_key",
            "workspace_id",
            "source_agent_id",
            "source_session_id",
            "status",
            "importance",
            "summary",
            "revision",
        }.isdisjoint(memory_columns)
        assert {"agent_id", "conversation_id", "confidence"} <= memory_columns
        assert {
            "share_user",
            "share_workspace",
        }.isdisjoint(_columns(connection, "user_memory_settings"))
        assert "uq_user_memory_scope_fingerprint" not in _index_names(
            connection, "user_memories"
        )
        unique_names = {
            row[1]
            for row in connection.execute("pragma index_list(user_memories)")
            if row[2]
        }
        assert unique_names

        rows = {
            row[0]: row
            for row in connection.execute(
                "select id, content, agent_id, conversation_id, confidence from user_memories"
            )
        }
        assert rows["memory-legacy"] == (
            "memory-legacy",
            "legacy content",
            None,
            "conv-legacy",
            0.9,
        )

        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                """
                insert into user_memories (
                    id, user_id, agent_id, kind, content, fingerprint, confidence
                ) values (
                    'downgrade-duplicate', 'user-1', 'agent-7', 'fact',
                    'duplicate', 'fp-agent', 0.5
                )
                """
            )

    _alembic(db_path, "upgrade", SCOPE_REVISION)
    with sqlite3.connect(db_path) as connection:
        row = connection.execute(
            "select scope, scope_key, source_agent_id, source_session_id, importance, revision "
            "from user_memories where id = 'memory-legacy'"
        ).fetchone()
    assert row == ("agent", "agent:legacy", None, "conv-legacy", 0.9, 1)


def test_model_matches_migration_contract() -> None:
    columns = UserMemory.__table__.columns
    assert columns["scope"].default.arg == "agent"
    assert columns["scope"].nullable is False
    assert columns["workspace_id"].nullable is True
    assert columns["source_agent_id"].nullable is True
    assert columns["source_session_id"].nullable is True
    assert columns["status"].default.arg == "active"
    assert columns["importance"].default.arg == 0.5
    assert columns["summary"].nullable is True
    assert columns["revision"].default.arg == 1
    assert columns["scope_key"].nullable is False

    index_names = {index.name for index in UserMemory.__table__.indexes}
    assert "uq_user_memory_scope_fingerprint" in index_names
    assert "ix_user_memories_user_scope_agent" in index_names
    assert "ix_user_memories_user_scope_workspace" in index_names
    unique = next(
        index
        for index in UserMemory.__table__.indexes
        if index.name == "uq_user_memory_scope_fingerprint"
    )
    assert unique.unique is True
    assert [column.name for column in unique.columns] == [
        "user_id",
        "scope_key",
        "fingerprint",
    ]

    checks = {
        constraint.name
        for constraint in UserMemory.__table__.constraints
        if isinstance(constraint, CheckConstraint)
    }
    assert "ck_user_memory_scope" in checks
    assert "ck_user_memory_scope" in checks and "workspace_id IS NOT NULL" in MEMORY_SCOPE_CHECK

    settings = UserMemorySettings.__table__.columns
    assert settings["share_user"].default.arg is False
    assert settings["share_workspace"].default.arg is False
    assert settings["read_enabled"].default.arg is True
    assert settings["write_enabled"].default.arg is True
