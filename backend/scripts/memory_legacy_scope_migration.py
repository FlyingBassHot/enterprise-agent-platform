"""Restore the owning agent for memories written before agent ids were stored.

Rows in ``user_memories`` whose ``scope_key`` is ``agent:legacy`` were created
while the extraction path did not persist the writing agent. They are owned by
exactly one user and are only readable through a ``NULL`` agent lookup, which
the runtime never performs for a real execution. This script reconstructs the
missing ``agent_id``/``scope_key`` from evidence that already exists:

* ``user_memories.conversation_id`` -> ``conversations.id``
* ``conversations.user_id`` must equal ``user_memories.user_id``
* every ``agent_executions`` row of that conversation must belong to the same
  agent and user, and that agent must equal ``conversations.agent_id``
* every message execution in the conversation must agree with that agent
* the memory must have been written within seconds of an execution finishing
* no existing row may occupy the target ``(user_id, scope_key, fingerprint)``
  unique key

Only rows where every check passes are migrated. Anything weaker is reported
and left untouched. The script never changes ``user_id``, ``scope``,
``status``, ``workspace_id``, content, revision or ``index_status``; it never
touches Qdrant or index generations, so a later reindex is still required.

Dry run is the default: it writes a JSON report with the full evidence table
into ``reports/rag-delivery/``. ``--apply`` performs the guarded update inside
one transaction and writes a row-level snapshot plus rollback SQL.

Run inside the backend container (the database lives there)::

    python scripts/memory_legacy_scope_migration.py --db /data/platform.db
    python scripts/memory_legacy_scope_migration.py --db /data/platform.db --apply
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

LEGACY_SCOPE_KEY = "agent:legacy"
UPDATABLE_STATUSES = frozenset({"active", "conflicted"})
MAX_CREATION_LAG_SECONDS = 600.0
REPORT_PREFIX = "memory-legacy-migration"


class MigrationError(RuntimeError):
    """Raised when the database is not in the expected shape."""


def utc_stamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")


def repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def connect(path: Path, *, readonly: bool) -> sqlite3.Connection:
    if not path.exists():
        raise MigrationError(f"database not found: {path}")
    if readonly:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)
    else:
        conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def row_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


def content_sha256(content: str | None) -> str:
    return hashlib.sha256(str(content or "").encode("utf-8")).hexdigest()


def excerpt(content: str | None, limit: int = 120) -> str:
    text = " ".join(str(content or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    text = str(value).replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed.replace(tzinfo=None) if parsed.tzinfo else parsed


def seconds_between(left: datetime | None, right: datetime | None) -> float | None:
    if left is None or right is None:
        return None
    return (left - right).total_seconds()


@dataclass
class Decision:
    """One legacy row plus the evidence that decides its fate."""

    row: dict[str, Any]
    conversation: dict[str, Any] | None
    agent: dict[str, Any] | None
    executions: list[dict[str, Any]] = field(default_factory=list)
    message_count: int = 0
    message_execution_agents: list[str] = field(default_factory=list)
    nearest_execution_delta: float | None = None
    target_agent_id: str | None = None
    target_scope_key: str | None = None
    collision_memory_id: str | None = None
    checks: list[dict[str, Any]] = field(default_factory=list)
    hard_failures: list[str] = field(default_factory=list)
    soft_failures: list[str] = field(default_factory=list)

    def add(self, name: str, ok: bool, detail: str, *, soft: bool = False) -> None:
        self.checks.append({"check": name, "ok": bool(ok), "detail": detail})
        if ok:
            return
        (self.soft_failures if soft else self.hard_failures).append(f"{name}: {detail}")

    @property
    def classification(self) -> str:
        if self.hard_failures:
            return "unknown"
        if self.collision_memory_id:
            return "blocked"
        if self.soft_failures:
            return "suspect"
        return "certain"

    @property
    def action(self) -> str:
        return "migrate" if self.classification == "certain" else "leave"

    def evidence(self) -> dict[str, Any]:
        conv = self.conversation or {}
        agent = self.agent or {}
        return {
            "memory_id": self.row["id"],
            "user_id": self.row["user_id"],
            "status": self.row["status"],
            "scope": self.row["scope"],
            "scope_key": self.row["scope_key"],
            "agent_id": self.row["agent_id"],
            "workspace_id": self.row["workspace_id"],
            "conversation_id": self.row["conversation_id"],
            "source_session_id": self.row["source_session_id"],
            "source_agent_id": self.row["source_agent_id"],
            "created_at": self.row["created_at"],
            "content_sha256": content_sha256(self.row["content"]),
            "content_excerpt": excerpt(self.row["content"]),
            "conversation": {
                "id": conv.get("id"),
                "title": conv.get("title"),
                "user_id": conv.get("user_id"),
                "agent_id": conv.get("agent_id"),
                "created_at": conv.get("created_at"),
            }
            if self.conversation
            else None,
            "agent": {
                "id": agent.get("id"),
                "name": agent.get("name"),
                "status": agent.get("status"),
                "owner_id": agent.get("owner_id"),
                "visibility": agent.get("visibility"),
            }
            if self.agent
            else None,
            "executions": {
                "count": len(self.executions),
                "distinct_agents": sorted(
                    {str(item["agent_id"]) for item in self.executions}
                ),
                "distinct_users": sorted(
                    {str(item["user_id"]) for item in self.executions}
                ),
                "first": min(
                    (str(item["created_at"]) for item in self.executions), default=None
                ),
                "last_finish": max(
                    (str(item["finished_at"]) for item in self.executions), default=None
                ),
                "statuses": sorted(
                    {str(item["status"]) for item in self.executions}
                ),
            },
            "messages": {
                "count": self.message_count,
                "execution_agents": self.message_execution_agents,
            },
            "nearest_execution_finish_delta_seconds": (
                round(self.nearest_execution_delta, 3)
                if self.nearest_execution_delta is not None
                else None
            ),
            "target": {
                "agent_id": self.target_agent_id,
                "scope_key": self.target_scope_key,
            },
            "collision_memory_id": self.collision_memory_id,
            "checks": self.checks,
            "classification": self.classification,
            "action": self.action,
            "reasons": [
                *(f"hard: {item}" for item in self.hard_failures),
                *(f"soft: {item}" for item in self.soft_failures),
            ],
        }


def load_legacy_rows(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [
        dict(row)
        for row in conn.execute(
            """
            select * from user_memories
            where scope_key = ?
            order by created_at, id
            """,
            (LEGACY_SCOPE_KEY,),
        )
    ]


def load_distribution(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [
        dict(row)
        for row in conn.execute(
            """
            select scope, agent_id, scope_key, status, index_status, count(*) as n
            from user_memories
            group by 1, 2, 3, 4, 5
            order by n desc, scope_key
            """
        )
    ]


def load_conversation(conn: sqlite3.Connection, conversation_id: str | None) -> Any:
    if not conversation_id:
        return None
    return conn.execute(
        """
        select id, title, user_id, agent_id, created_at, updated_at,
               parent_conversation_id, workspace_path
        from conversations where id = ?
        """,
        (conversation_id,),
    ).fetchone()


def load_agent(conn: sqlite3.Connection, agent_id: str | None) -> Any:
    if not agent_id:
        return None
    return conn.execute(
        "select id, name, status, owner_id, visibility from agents where id = ?",
        (agent_id,),
    ).fetchone()


def load_executions(conn: sqlite3.Connection, conversation_id: str | None) -> list[dict[str, Any]]:
    if not conversation_id:
        return []
    return [
        dict(row)
        for row in conn.execute(
            """
            select id, agent_id, user_id, status, created_at, finished_at
            from agent_executions
            where conversation_id = ?
            order by created_at
            """,
            (conversation_id,),
        )
    ]


def load_message_evidence(
    conn: sqlite3.Connection, conversation_id: str | None
) -> tuple[int, list[str]]:
    if not conversation_id:
        return 0, []
    count = int(
        conn.execute(
            "select count(*) from messages where conversation_id = ?",
            (conversation_id,),
        ).fetchone()[0]
    )
    agents = [
        str(row[0])
        for row in conn.execute(
            """
            select distinct e.agent_id
            from messages msg
            join agent_executions e on e.id = msg.execution_id
            where msg.conversation_id = ? and e.agent_id is not null
            """,
            (conversation_id,),
        )
    ]
    return count, sorted(agents)


def find_target_collision(
    conn: sqlite3.Connection,
    *,
    row: dict[str, Any],
    target_scope_key: str | None,
) -> str | None:
    if not target_scope_key:
        return None
    hit = conn.execute(
        """
        select id from user_memories
        where user_id = ? and scope_key = ? and fingerprint = ? and id <> ?
        """,
        (row["user_id"], target_scope_key, row["fingerprint"], row["id"]),
    ).fetchone()
    return str(hit[0]) if hit is not None else None


def decide(conn: sqlite3.Connection, row: dict[str, Any]) -> Decision:
    conversation = load_conversation(conn, row.get("conversation_id"))
    conv = row_dict(conversation)
    agent_id = (conv or {}).get("agent_id")
    decision = Decision(
        row=row,
        conversation=conv,
        agent=row_dict(load_agent(conn, agent_id)),
        executions=load_executions(conn, row.get("conversation_id")),
        target_agent_id=agent_id,
        target_scope_key=f"agent:{agent_id}" if agent_id else None,
    )
    decision.message_count, decision.message_execution_agents = load_message_evidence(
        conn, row.get("conversation_id")
    )

    memory_created = parse_ts(row.get("created_at"))
    deltas = [
        delta
        for execution in decision.executions
        if (finish := parse_ts(execution.get("finished_at"))) is not None
        and (delta := seconds_between(memory_created, finish)) is not None
    ]
    decision.nearest_execution_delta = (
        min(abs(delta) for delta in deltas) if deltas else None
    )
    decision.collision_memory_id = find_target_collision(
        conn, row=row, target_scope_key=decision.target_scope_key
    )

    decision.add(
        "row is an agent-scope legacy row",
        row.get("scope") == "agent"
        and row.get("agent_id") is None
        and row.get("workspace_id") is None
        and row.get("scope_key") == LEGACY_SCOPE_KEY,
        "scope/agent_id/workspace_id/scope_key must be agent/NULL/NULL/agent:legacy",
    )
    decision.add(
        "row status is migratable",
        row.get("status") in UPDATABLE_STATUSES,
        f"status={row.get('status')!r}",
        soft=True,
    )
    decision.add(
        "conversation exists",
        decision.conversation is not None,
        f"conversation_id={row.get('conversation_id')!r}",
    )
    decision.add(
        "conversation owner matches memory owner",
        bool(conv) and conv.get("user_id") == row.get("user_id"),
        f"conversation.user_id={conv.get('user_id')!r} memory.user_id={row.get('user_id')!r}"
        if conv
        else "missing conversation",
    )
    decision.add(
        "conversation carries an agent id",
        bool(agent_id),
        f"conversation.agent_id={agent_id!r}",
    )
    decision.add(
        "agent row exists",
        decision.agent is not None,
        f"agent_id={agent_id!r}",
    )
    decision.add(
        "conversation has executions",
        len(decision.executions) > 0,
        f"execution_count={len(decision.executions)}",
    )
    execution_agents = {str(item["agent_id"]) for item in decision.executions}
    decision.add(
        "all executions use the conversation agent",
        execution_agents == {str(agent_id)} if agent_id else False,
        f"execution_agents={sorted(execution_agents)} conversation_agent={agent_id!r}",
    )
    execution_users = {str(item["user_id"]) for item in decision.executions}
    decision.add(
        "all executions belong to the memory owner",
        execution_users == {str(row.get("user_id"))},
        f"execution_users={sorted(execution_users)}",
    )
    decision.add(
        "message executions agree with the conversation agent",
        set(decision.message_execution_agents) <= ({str(agent_id)} if agent_id else set()),
        f"message_execution_agents={decision.message_execution_agents}",
        soft=True,
    )
    decision.add(
        "memory was written next to an execution",
        decision.nearest_execution_delta is not None
        and decision.nearest_execution_delta <= MAX_CREATION_LAG_SECONDS,
        (
            f"nearest_finish_delta={decision.nearest_execution_delta:.3f}s"
            if decision.nearest_execution_delta is not None
            else "no finished execution"
        ),
        soft=True,
    )
    decision.add(
        "source session points at the same conversation",
        row.get("source_session_id") == row.get("conversation_id"),
        f"source_session_id={row.get('source_session_id')!r}",
        soft=True,
    )
    decision.add(
        "memory was not created before its conversation",
        (
            parse_ts(row.get("created_at")) is not None
            and parse_ts(conv.get("created_at")) is not None
            and parse_ts(row["created_at"]) >= parse_ts(conv["created_at"])  # type: ignore[index]
        )
        if conv
        else False,
        f"memory.created_at={row.get('created_at')!r} conversation.created_at={(conv or {}).get('created_at')!r}",
        soft=True,
    )
    # A collision is not a missing-evidence failure: it means another row already
    # owns the target (user_id, scope_key, fingerprint) key, so the row is left
    # untouched and classified ``blocked`` instead of being force-updated.
    return decision


def build_plan(conn: sqlite3.Connection) -> list[Decision]:
    return [decide(conn, row) for row in load_legacy_rows(conn)]


def update_statement(decision: Decision) -> tuple[str, tuple[Any, ...]]:
    row = decision.row
    sql = """
        update user_memories
        set agent_id = ?, scope_key = ?
        where id = ?
          and user_id = ?
          and scope_key = ?
          and agent_id is null
          and scope = 'agent'
          and status = ?
          and fingerprint = ?
    """
    params = (
        decision.target_agent_id,
        decision.target_scope_key,
        row["id"],
        row["user_id"],
        LEGACY_SCOPE_KEY,
        row["status"],
        row["fingerprint"],
    )
    return sql, params


def rollback_statements(decision: Decision) -> list[str]:
    row = decision.row
    assert decision.target_agent_id and decision.target_scope_key
    return [
        "UPDATE user_memories SET agent_id = NULL, scope_key = 'agent:legacy'",
        (
            f" WHERE id = '{row['id']}' AND user_id = '{row['user_id']}'"
            f" AND scope_key = '{decision.target_scope_key}'"
            f" AND agent_id = '{decision.target_agent_id}'"
            f" AND content_version = {int(row['content_version'])}"
            f" AND revision = {int(row['revision'])}"
            f" AND status = '{row['status']}';"
        ),
    ]


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=False) + "\n",
        encoding="utf-8",
    )


def write_snapshot(path: Path, conn: sqlite3.Connection, memory_ids: list[str]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for memory_id in memory_ids:
        row = conn.execute("select * from user_memories where id = ?", (memory_id,)).fetchone()
        if row is not None:
            rows.append(dict(row))
    write_json(
        path,
        {
            "generated_at": datetime.now(UTC).isoformat(),
            "table": "user_memories",
            "row_count": len(rows),
            "rows": rows,
        },
    )
    return rows


def assert_plan_invariants(decisions: list[Decision], *, user_ids: set[str]) -> None:
    for decision in decisions:
        row = decision.row
        if decision.action != "migrate":
            continue
        if row["user_id"] not in user_ids:
            raise MigrationError(f"unexpected user id on {row['id']}")
        if row["scope"] != "agent" or row["workspace_id"] is not None:
            raise MigrationError(f"scope invariant broken on {row['id']}")
        if row["agent_id"] is not None or row["scope_key"] != LEGACY_SCOPE_KEY:
            raise MigrationError(f"legacy invariant broken on {row['id']}")
        if decision.target_agent_id is None:
            raise MigrationError(f"missing target agent on {row['id']}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default="/data/platform.db", help="SQLite database path")
    parser.add_argument(
        "--report-dir",
        default=str(repo_root() / "reports" / "rag-delivery"),
        help="directory for the JSON report, snapshot and rollback SQL",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="perform the guarded update (default: dry run, report only)",
    )
    parser.add_argument(
        "--timestamp",
        default=None,
        help="override the report timestamp suffix (default: current UTC)",
    )
    args = parser.parse_args(argv)

    db_path = Path(args.db)
    report_dir = Path(args.report_dir)
    stamp = args.timestamp or utc_stamp()
    mode = "apply" if args.apply else "dry-run"

    read_conn = connect(db_path, readonly=True)
    decisions = build_plan(read_conn)
    before_distribution = load_distribution(read_conn)
    legacy_total = len(decisions)
    if legacy_total == 0:
        print(f"no {LEGACY_SCOPE_KEY} rows found; nothing to do")
    user_ids = {str(item.row["user_id"]) for item in decisions}
    assert_plan_invariants(decisions, user_ids=user_ids)

    certain = [item for item in decisions if item.action == "migrate"]
    skipped = [item for item in decisions if item.action != "migrate"]
    targets: dict[str, int] = {}
    for item in certain:
        assert item.target_agent_id is not None
        targets[item.target_agent_id] = targets.get(item.target_agent_id, 0) + 1

    report: dict[str, Any] = {
        "task": "memory-legacy-scope-migration",
        "generated_at": datetime.now(UTC).isoformat(),
        "mode": mode,
        "database": {
            "path": str(db_path),
            "size_bytes": db_path.stat().st_size,
        },
        "policy": {
            "allowed_mutations": ["user_memories.agent_id", "user_memories.scope_key"],
            "untouched": [
                "user_id",
                "scope",
                "workspace_id",
                "status",
                "content",
                "fingerprint",
                "revision",
                "content_version",
                "index_status",
                "deleted_at",
                "source_agent_id",
                "source_session_id",
                "updated_at",
            ],
            "forbidden": [
                "cross-user moves",
                "share_user/share_workspace changes",
                "deletions",
                "conflicted status changes",
                "Qdrant writes",
                "index generation changes",
            ],
            "evidence_criteria": {
                "conversation_owner_matches_memory": True,
                "conversation_agent_id_required": True,
                "all_conversation_executions_single_agent_and_user": True,
                "memory_agent_equals_execution_agent": True,
                "message_execution_agent_agrees": True,
                "max_nearest_execution_finish_delta_seconds": MAX_CREATION_LAG_SECONDS,
                "target_scope_key_unique": True,
            },
        },
        "before": {
            "legacy_total": legacy_total,
            "legacy_users": sorted(user_ids),
            "legacy_statuses": sorted({str(item.row["status"]) for item in decisions}),
            "distribution": before_distribution,
        },
        "summary": {
            "certain": len(certain),
            "suspect": sum(1 for item in decisions if item.classification == "suspect"),
            "unknown": sum(1 for item in decisions if item.classification == "unknown"),
            "blocked": sum(1 for item in decisions if item.classification == "blocked"),
            "migrate": len(certain),
            "leave": len(skipped),
            "targets": dict(sorted(targets.items())),
        },
        "decisions": [item.evidence() for item in decisions],
        "skipped": [item.evidence() for item in skipped],
        "planned_updates": [
            {
                "memory_id": item.row["id"],
                "user_id": item.row["user_id"],
                "from": {
                    "agent_id": item.row["agent_id"],
                    "scope_key": item.row["scope_key"],
                },
                "to": {
                    "agent_id": item.target_agent_id,
                    "scope_key": item.target_scope_key,
                },
            }
            for item in certain
        ],
    }

    if not certain:
        report["result"] = {"applied": 0, "reason": "no certain decisions"}
        write_json(report_dir / f"{REPORT_PREFIX}-{stamp}.json", report)
        print(json.dumps(report["summary"], ensure_ascii=False))
        return 0

    if not args.apply:
        report["result"] = {
            "applied": 0,
            "reason": "dry run; re-run with --apply",
        }
        report_path = report_dir / f"{REPORT_PREFIX}-{stamp}.json"
        write_json(report_path, report)
        print(json.dumps(report["summary"], ensure_ascii=False))
        print(f"report: {report_path}")
        return 0

    snapshot_path = report_dir / f"{REPORT_PREFIX}-snapshot-{stamp}.json"
    rollback_path = report_dir / f"{REPORT_PREFIX}-rollback-{stamp}.sql"
    memory_ids = [item.row["id"] for item in decisions]
    read_conn.close()
    snapshot_conn = connect(db_path, readonly=True)
    try:
        before_rows = write_snapshot(snapshot_path, snapshot_conn, memory_ids)
    finally:
        snapshot_conn.close()

    write_conn = connect(db_path, readonly=False)
    applied: list[str] = []
    try:
        write_conn.execute("BEGIN IMMEDIATE")
        for item in certain:
            sql, params = update_statement(item)
            cursor = write_conn.execute(sql, params)
            if cursor.rowcount != 1:
                raise MigrationError(
                    f"guarded update matched {cursor.rowcount} rows for {item.row['id']}"
                )
            applied.append(item.row["id"])
        write_conn.commit()
    except Exception:
        write_conn.rollback()
        raise
    finally:
        write_conn.close()

    verify_conn = connect(db_path, readonly=True)
    after_distribution = load_distribution(verify_conn)
    remaining_legacy = len(load_legacy_rows(verify_conn))
    after_rows = write_snapshot(
        report_dir / f"{REPORT_PREFIX}-after-{stamp}.json", verify_conn, memory_ids
    )
    verify_conn.close()

    before_by_id = {row["id"]: row for row in before_rows}
    after_by_id = {row["id"]: row for row in after_rows}
    invariants = {
        "rows_updated": len(applied),
        "row_count_stable": len(before_by_id) == len(after_by_id),
        "user_id_unchanged": all(
            before_by_id[mid]["user_id"] == after_by_id[mid]["user_id"]
            for mid in before_by_id
            if mid in after_by_id
        ),
        "status_unchanged": all(
            before_by_id[mid]["status"] == after_by_id[mid]["status"]
            for mid in before_by_id
            if mid in after_by_id
        ),
        "scope_unchanged": all(
            before_by_id[mid]["scope"] == after_by_id[mid]["scope"]
            for mid in before_by_id
            if mid in after_by_id
        ),
        "workspace_id_unchanged": all(
            before_by_id[mid]["workspace_id"] == after_by_id[mid]["workspace_id"]
            for mid in before_by_id
            if mid in after_by_id
        ),
        "content_unchanged": all(
            content_sha256(before_by_id[mid]["content"])
            == content_sha256(after_by_id[mid]["content"])
            for mid in before_by_id
            if mid in after_by_id
        ),
        "fingerprint_unchanged": all(
            before_by_id[mid]["fingerprint"] == after_by_id[mid]["fingerprint"]
            for mid in before_by_id
            if mid in after_by_id
        ),
        "revision_unchanged": all(
            before_by_id[mid]["revision"] == after_by_id[mid]["revision"]
            for mid in before_by_id
            if mid in after_by_id
        ),
        "content_version_unchanged": all(
            before_by_id[mid]["content_version"] == after_by_id[mid]["content_version"]
            for mid in before_by_id
            if mid in after_by_id
        ),
        "index_status_unchanged": all(
            before_by_id[mid]["index_status"] == after_by_id[mid]["index_status"]
            for mid in before_by_id
            if mid in after_by_id
        ),
        "updated_at_unchanged": all(
            before_by_id[mid]["updated_at"] == after_by_id[mid]["updated_at"]
            for mid in before_by_id
            if mid in after_by_id
        ),
        "only_target_columns_changed": all(
            {
                key
                for key in before_by_id[mid]
                if before_by_id[mid][key] != after_by_id[mid][key]
            }
            <= {"agent_id", "scope_key"}
            for mid in before_by_id
            if mid in after_by_id
        ),
    }
    if not all(
        value for key, value in invariants.items() if key not in {"rows_updated"}
    ):
        raise MigrationError(f"post-update invariants failed: {invariants}")

    rollback_lines = [
        f"-- rollback for {REPORT_PREFIX}-{stamp}",
        f"-- generated_at: {datetime.now(UTC).isoformat()}",
        "-- reverse only rows whose content_version/revision/status still match.",
        "PRAGMA busy_timeout=30000;",
        "BEGIN IMMEDIATE;",
        "",
    ]
    for item in certain:
        rollback_lines.extend(rollback_statements(item))
        rollback_lines.append("")
    rollback_lines.extend(["COMMIT;", ""])
    rollback_path.parent.mkdir(parents=True, exist_ok=True)
    rollback_path.write_text("\n".join(rollback_lines), encoding="utf-8")

    report["result"] = {
        "applied": len(applied),
        "snapshot": str(snapshot_path),
        "after_snapshot": str(report_dir / f"{REPORT_PREFIX}-after-{stamp}.json"),
        "rollback": str(rollback_path),
        "invariants": invariants,
        "legacy_remaining": remaining_legacy,
        "reindex_required": True,
        "reindex_reason": (
            "all migrated rows keep index_status='pending'; their Qdrant payload "
            "(agent_id/scope_key) can only be produced by the memory index job"
        ),
    }
    report["after"] = {"distribution": after_distribution}
    report_path = report_dir / f"{REPORT_PREFIX}-{stamp}.json"
    write_json(report_path, report)
    print(json.dumps(report["summary"], ensure_ascii=False))
    print(f"applied: {len(applied)}; remaining legacy: {remaining_legacy}")
    print(f"report: {report_path}")
    print(f"rollback: {rollback_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
