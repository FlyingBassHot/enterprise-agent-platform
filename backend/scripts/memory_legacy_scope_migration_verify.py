"""Read-only verification for the legacy memory scope migration.

Checks, in order:

1. Production SQLite state: no ``agent:legacy`` rows remain, every active row
   carries an agent id, and the pre-migration snapshot differs only in
   ``agent_id``/``scope_key``.
2. The real runtime retrieval path (``MemoryService._retrieve_items``) on a
   throwaway copy of the production database: each agent sees only its own
   agent-scope memories; the other user sees none of them; the NULL-agent
   legacy path returns nothing.
3. The same copy with synthetic user/workspace rows: user scope is gated by
   ``share_user`` and never crosses users; workspace scope is gated by
   ``share_workspace`` plus the exact workspace id; agent scope stays exact.
4. ``RetrievalService._keyword_memories`` (the semantic candidate path) on the
   copy: agent scope filter matches the migrated rows and never the legacy
   NULL bucket.
5. Read-only Qdrant scroll: whether the migrated memory ids have points and
   what payload agent id they carry. The migration deliberately leaves this
   alone; a reindex job is still required.

The production database is only ever opened with ``mode=ro``. All mutation
happens inside a temporary copy, which is deleted before exit.

Run inside the backend container::

    PYTHONPATH=/app python scripts/memory_legacy_scope_migration_verify.py \
        --db /data/platform.db --report-dir /host-home/.../reports/rag-delivery
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sqlite3
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import get_settings
from app.core.contracts import UserContext
from app.modules.memory.models import fingerprint_for
from app.modules.memory.service import MemoryService, _MemorySwitches
from app.modules.retrieval.service import RetrievalService, _MemoryAccess

LEGACY_SCOPE_KEY = "agent:legacy"
REPORT_PREFIX = "memory-legacy-migration-verify"
TARGET_AGENTS = {
    "37b2909b-77c0-446a-b986-524d6b5c68f9": "3asdfasdf",
    "71612739-9fde-4eec-abed-5e88880e1fb8": "test5",
    "b8c0bf9f-5738-4ac0-8a06-7d05a3c16cdb": "test1",
}
OWNER = "78c6c8f8-47e2-4a92-a9ec-acca7a1866da"
OTHER_USER = "e562adf0-b0ab-4471-8e17-3e06df02e387"
SYNTHETIC = "ZZMARKER"


def connect_readonly(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def copy_database(source: Path, destination: Path) -> None:
    src = connect_readonly(source)
    dst = sqlite3.connect(destination)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


def latest_snapshot(report_dir: Path) -> Path | None:
    snapshots = sorted(report_dir.glob("memory-legacy-migration-snapshot-*.json"))
    return snapshots[-1] if snapshots else None


def check(name: str, ok: bool, detail: Any) -> dict[str, Any]:
    return {"check": name, "ok": bool(ok), "detail": detail}


class ReadOnlyMemoryService(MemoryService):
    """No semantic candidate (Qdrant untouched) and no access-counter writes."""

    def semantic_index(self):  # noqa: D102 - test subclass
        return None

    async def _touch_access(self, memory_ids):  # noqa: D102 - test subclass
        return None


def insert_synthetic_rows(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = [
        # user scope: one row per user, visible only with share_user, never across users
        ("synthetic-user-1", "user", None, None, "user", "synthetic-user-1"),
        ("synthetic-user-2", "user", None, None, "user", "synthetic-user-2"),
        # workspace scope: exact workspace id required
        ("synthetic-user-1", "workspace", None, "synthetic-ws-1", "workspace:synthetic-ws-1", "synthetic-ws-1"),
        ("synthetic-user-1", "workspace", None, "synthetic-ws-2", "workspace:synthetic-ws-2", "synthetic-ws-2"),
        # agent scope: two agents for user 1, one for user 2
        ("synthetic-user-1", "agent", "synthetic-agent-a", None, "agent:synthetic-agent-a", "synthetic-agent-a"),
        ("synthetic-user-1", "agent", "synthetic-agent-b", None, "agent:synthetic-agent-b", "synthetic-agent-b"),
        ("synthetic-user-2", "agent", "synthetic-agent-a", None, "agent:synthetic-agent-a", "synthetic-agent-a"),
    ]
    created = "2026-12-10 00:00:00"
    for user_id, scope, agent_id, workspace_id, scope_key, label in rows:
        content = f"{SYNTHETIC} {label} {scope} row for {user_id}"
        conn.execute(
            """
            insert into user_memories (
                id, user_id, kind, content, fingerprint, confidence,
                created_at, updated_at, agent_id, scope, workspace_id,
                status, importance, revision, scope_key, subject_type,
                content_version, observation_count, index_status, access_count
            ) values (?, ?, 'preference', ?, ?, 0.9, ?, ?, ?, ?, ?, 'active',
                      0.9, 1, ?, 'user', 1, 1, 'pending', 0)
            """,
            (
                f"synthetic-{label}-{scope}-{user_id}",
                user_id,
                content,
                fingerprint_for(content),
                created,
                created,
                agent_id,
                scope,
                workspace_id,
                scope_key,
            ),
        )
    settings = {
        "synthetic-user-1": (0, 0),
        "synthetic-user-2": (1, 0),
    }
    for user_id, (share_user, share_workspace) in settings.items():
        conn.execute(
            """
            insert into user_memory_settings (
                user_id, read_enabled, write_enabled, share_user, share_workspace,
                created_at, updated_at
            ) values (?, 1, 1, ?, ?, ?, ?)
            """,
            (user_id, share_user, share_workspace, created, created),
        )
    conn.commit()
    return [
        {
            "id": f"synthetic-{label}-{scope}-{user_id}",
            "user_id": user_id,
            "scope": scope,
            "agent_id": agent_id,
            "workspace_id": workspace_id,
            "scope_key": scope_key,
        }
        for user_id, scope, agent_id, workspace_id, scope_key, label in rows
    ]


def update_settings(
    conn: sqlite3.Connection, user_id: str, *, share_user: bool, share_workspace: bool
) -> None:
    conn.execute(
        """
        insert into user_memory_settings (
            user_id, read_enabled, write_enabled, share_user, share_workspace,
            created_at, updated_at
        ) values (?, 1, 1, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
        on conflict(user_id) do update set
            share_user = excluded.share_user,
            share_workspace = excluded.share_workspace
        """,
        (user_id, int(share_user), int(share_workspace)),
    )
    conn.commit()


def memory_agent_map(conn: sqlite3.Connection, ids: list[str]) -> dict[str, dict[str, Any]]:
    if not ids:
        return {}
    placeholders = ",".join("?" for _ in ids)
    return {
        str(row["id"]): dict(row)
        for row in conn.execute(
            f"select id, user_id, scope, agent_id, workspace_id, scope_key, status "
            f"from user_memories where id in ({placeholders})",
            ids,
        )
    }


async def run_retrieval_matrix(
    db_path: Path, conn: sqlite3.Connection
) -> list[dict[str, Any]]:
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    factory = async_sessionmaker(engine, expire_on_commit=False)
    service = ReadOnlyMemoryService(factory, semantic_index=None)
    results: list[dict[str, Any]] = []

    async def hits(
        user_id: str,
        agent_id: str | None,
        query: str,
        *,
        workspace_id: str | None = None,
        switches: _MemorySwitches | None = None,
    ) -> list[str]:
        found = await service._retrieve_items(
            user_id,
            agent_id,
            query,
            workspace_id=workspace_id,
            limit=24,
            switches=switches or _MemorySwitches(),
        )
        return [item.id for item in found]

    try:
        for agent_id in TARGET_AGENTS:
            ids = await hits(OWNER, agent_id, "交易明细审计报告")
            mapped = memory_agent_map(conn, ids)
            wrong_agent = [
                memory_id
                for memory_id in ids
                if (mapped.get(memory_id) or {}).get("agent_id") != agent_id
            ]
            results.append(
                check(
                    f"agent scope: owner + {agent_id} sees only its rows",
                    bool(ids) and not wrong_agent,
                    {
                        "hits": len(ids),
                        "sample": ids[:3],
                        "wrong_agent_ids": wrong_agent,
                    },
                )
            )
            other_user_ids = await hits(OTHER_USER, agent_id, "交易明细审计报告")
            results.append(
                check(
                    f"cross-user: other user cannot read {agent_id} rows",
                    other_user_ids == [],
                    {"hits": other_user_ids},
                )
            )

        legacy_ids = await hits(OWNER, None, "交易明细审计报告")
        results.append(
            check(
                "NULL-agent legacy path returns nothing",
                legacy_ids == [],
                {"hits": legacy_ids},
            )
        )

        # Synthetic matrix: user / workspace / agent gating on the same code path.
        def synthetic_ids(scope: str, **match: Any) -> set[str]:
            rows = conn.execute(
                "select id from user_memories where content like ? and scope = ?",
                (f"%{SYNTHETIC}%", scope),
            ).fetchall()
            ids = {str(row[0]) for row in rows}
            for key, value in match.items():
                ids &= {
                    str(row[0])
                    for row in conn.execute(
                        f"select id from user_memories where id in ({','.join('?' for _ in ids)}) "
                        f"and {key} = ?",
                        [*ids, value],
                    )
                } if ids else set()
            return ids

        user_1_row = synthetic_ids("user", user_id="synthetic-user-1")
        user_2_row = synthetic_ids("user", user_id="synthetic-user-2")
        ws_1_row = synthetic_ids("workspace", workspace_id="synthetic-ws-1")
        ws_2_row = synthetic_ids("workspace", workspace_id="synthetic-ws-2")
        agent_a_u1 = synthetic_ids(
            "agent", agent_id="synthetic-agent-a", user_id="synthetic-user-1"
        )
        agent_b_u1 = synthetic_ids(
            "agent", agent_id="synthetic-agent-b", user_id="synthetic-user-1"
        )

        def subset(found: list[str], allowed: set[str]) -> bool:
            return set(found) <= allowed

        cases: list[tuple[str, str, str | None, str | None, _MemorySwitches, set[str]]] = [
            (
                "agent scope only (sharing off)",
                "synthetic-user-1",
                "synthetic-agent-a",
                None,
                _MemorySwitches(share_user=False, share_workspace=False),
                agent_a_u1,
            ),
            (
                "user scope visible with share_user",
                "synthetic-user-1",
                "synthetic-agent-a",
                None,
                _MemorySwitches(share_user=True, share_workspace=False),
                agent_a_u1 | user_1_row,
            ),
            (
                "workspace scope visible with share_workspace + exact id",
                "synthetic-user-1",
                "synthetic-agent-a",
                "synthetic-ws-1",
                _MemorySwitches(share_user=False, share_workspace=True),
                agent_a_u1 | ws_1_row,
            ),
            (
                "workspace scope hidden when workspace_id is absent",
                "synthetic-user-1",
                "synthetic-agent-a",
                None,
                _MemorySwitches(share_user=False, share_workspace=True),
                agent_a_u1,
            ),
            (
                "cross-agent: agent B sees only its own agent row",
                "synthetic-user-1",
                "synthetic-agent-b",
                None,
                _MemorySwitches(share_user=False, share_workspace=False),
                agent_b_u1,
            ),
            (
                "cross-user: user 2 never sees user 1 rows",
                "synthetic-user-2",
                "synthetic-agent-a",
                None,
                _MemorySwitches(share_user=True, share_workspace=False),
                {item for item in synthetic_ids("agent", user_id="synthetic-user-2")} | user_2_row,
            ),
        ]
        for name, user_id, agent_id, workspace_id, switches, allowed in cases:
            found = await hits(user_id, agent_id, SYNTHETIC, workspace_id=workspace_id, switches=switches)
            mapped = memory_agent_map(conn, found)
            forbidden = [
                memory_id
                for memory_id in found
                if (
                    (mapped.get(memory_id) or {}).get("user_id") != user_id
                    and (mapped.get(memory_id) or {}).get("scope") == "user"
                )
            ]
            results.append(
                check(
                    name,
                    subset(found, allowed) and not forbidden,
                    {
                        "hits": found,
                        "allowed": sorted(allowed),
                        "forbidden_user_rows": forbidden,
                    },
                )
            )

        no_ws = await hits(
            "synthetic-user-1",
            "synthetic-agent-a",
            SYNTHETIC,
            workspace_id="synthetic-ws-unknown",
            switches=_MemorySwitches(share_user=False, share_workspace=True),
        )
        results.append(
            check(
                "workspace scope: unrelated workspace id stays hidden",
                ws_2_row.isdisjoint(no_ws) and subset(no_ws, agent_a_u1),
                {"hits": no_ws, "workspace_2_row": sorted(ws_2_row)},
            )
        )
    finally:
        await engine.dispose()
    return results


async def run_retrieval_service_checks(
    db_path: Path, conn: sqlite3.Connection
) -> list[dict[str, Any]]:
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    factory = async_sessionmaker(engine, expire_on_commit=False)
    results: list[dict[str, Any]] = []
    try:
        for agent_id in TARGET_AGENTS:
            sample = conn.execute(
                "select content from user_memories where agent_id = ? and status = 'active' "
                "order by created_at limit 1",
                (agent_id,),
            ).fetchone()
            query = str(sample["content"]) if sample is not None else "交易明细审计报告"
            async with factory() as db:
                service = RetrievalService(db, settings=get_settings(), index=None)
                user = UserContext(user_id=OWNER, username="verify")
                access = _MemoryAccess(agent_id=agent_id, share_user=False, workspace_id=None)
                rows = await service._keyword_memories(
                    text=query,
                    user=user,
                    access=access,
                    limit=48,
                )
            mapped = memory_agent_map(conn, [row.id for row in rows])
            wrong = [
                row.id
                for row in rows
                if (mapped.get(row.id) or {}).get("agent_id") != agent_id
            ]
            results.append(
                check(
                    f"RetrievalService agent filter: {agent_id}",
                    bool(rows) and not wrong,
                    {"hits": len(rows), "wrong_agent_ids": wrong},
                )
            )
        async with factory() as db:
            service = RetrievalService(db, settings=get_settings(), index=None)
            user = UserContext(user_id=OWNER, username="verify")
            legacy_rows = await service._keyword_memories(
                text="交易明细审计报告",
                user=user,
                access=_MemoryAccess(agent_id="", share_user=False, workspace_id=None),
                limit=48,
            )
        results.append(
            check(
                "RetrievalService never reads the legacy NULL bucket",
                legacy_rows == [],
                {"hits": [row.id for row in legacy_rows]},
            )
        )
    finally:
        await engine.dispose()
    return results


def active_memory_generation(db: Path) -> dict[str, Any] | None:
    conn = connect_readonly(db)
    try:
        settings = get_settings()
        row = conn.execute(
            """
            select generation, physical_collection, index_version, status, activated_at
            from index_generations
            where collection = ? and status = 'active'
            order by activated_at desc limit 1
            """,
            (settings.qdrant_memory_collection,),
        ).fetchone()
        return dict(row) if row is not None else None
    finally:
        conn.close()


async def qdrant_audit(
    generation: dict[str, Any], memory_ids: list[str]
) -> dict[str, Any]:
    import httpx

    settings = get_settings()
    collection = str(generation["physical_collection"])
    result: dict[str, Any] = {
        "collection": collection,
        "generation": generation.get("generation"),
        "index_version": generation.get("index_version"),
        "points_for_ids": [],
        "total_points": None,
        "error": None,
    }
    try:
        async with httpx.AsyncClient(
            base_url=settings.qdrant_url.rstrip("/"),
            headers={"api-key": settings.qdrant_api_key or ""},
            timeout=10,
        ) as client:
            count = await client.post(
                f"/collections/{collection}/points/count",
                json={"exact": True},
            )
            if count.status_code < 400:
                result["total_points"] = count.json().get("result", {}).get("count")
            response = await client.post(
                f"/collections/{collection}/points/scroll",
                json={
                    "filter": {
                        "must": [
                            {"key": "memory_id", "match": {"any": memory_ids}}
                        ]
                    },
                    "limit": 100,
                    "with_payload": [
                        "memory_id",
                        "agent_id",
                        "scope",
                        "scope_key",
                        "content_version",
                        "index_version",
                    ],
                    "with_vector": False,
                },
            )
            response.raise_for_status()
            points = response.json().get("result", {}).get("points") or []
            result["points_for_ids"] = [
                {
                    "id": str(point.get("id")),
                    "memory_id": (point.get("payload") or {}).get("memory_id"),
                    "agent_id": (point.get("payload") or {}).get("agent_id"),
                    "scope": (point.get("payload") or {}).get("scope"),
                    "scope_key": (point.get("payload") or {}).get("scope_key"),
                    "index_version": (point.get("payload") or {}).get("index_version"),
                }
                for point in points
            ]
    except Exception as exc:  # noqa: BLE001 - diagnostics only, never a mutation
        result["error"] = f"{type(exc).__name__}: {exc}"
    return result


def production_checks(db: Path, snapshot_path: Path | None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    conn = connect_readonly(db)
    results: list[dict[str, Any]] = []
    try:
        legacy = conn.execute(
            "select count(*) from user_memories where scope_key = ? or agent_id is null",
            (LEGACY_SCOPE_KEY,),
        ).fetchone()[0]
        results.append(check("no legacy/NULL agent rows remain", legacy == 0, {"rows": legacy}))

        active = [
            dict(row)
            for row in conn.execute(
                "select agent_id, scope_key, count(*) as n from user_memories "
                "where status = 'active' group by 1, 2"
            )
        ]
        active_total = sum(int(row["n"]) for row in active)
        results.append(
            check(
                "active rows all carry exact agent scope",
                all(row["agent_id"] and row["scope_key"] == f"agent:{row['agent_id']}" for row in active),
                {"active_total": active_total, "by_agent": active},
            )
        )
        conflicted = conn.execute(
            "select id, user_id, agent_id, scope_key, status from user_memories where status = 'conflicted'"
        ).fetchall()
        results.append(
            check(
                "conflicted row untouched",
                len(conflicted) == 1
                and dict(conflicted[0])["user_id"] == OTHER_USER
                and dict(conflicted[0])["agent_id"] == "b8c0bf9f-5738-4ac0-8a06-7d05a3c16cdb",
                [dict(row) for row in conflicted],
            )
        )
        settings = [
            dict(row)
            for row in conn.execute(
                "select user_id, read_enabled, write_enabled, share_user, share_workspace "
                "from user_memory_settings"
            )
        ]
        owner_settings = next((row for row in settings if row["user_id"] == OWNER), None)
        results.append(
            check(
                "owner sharing switches unchanged (absent row = defaults)",
                owner_settings is None,
                {"settings": settings, "owner_row": owner_settings},
            )
        )

        snapshot_rows: list[dict[str, Any]] = []
        if snapshot_path and snapshot_path.exists():
            snapshot_rows = json.loads(snapshot_path.read_text(encoding="utf-8"))["rows"]
        current = {
            str(row["id"]): dict(row)
            for row in conn.execute("select * from user_memories")
        }
        changed_only_target = True
        unowned = []
        missing = []
        for before in snapshot_rows:
            memory_id = str(before["id"])
            after = current.get(memory_id)
            if after is None:
                missing.append(memory_id)
                continue
            diff = {key for key in before if before[key] != after[key]}
            if not diff <= {"agent_id", "scope_key"}:
                changed_only_target = False
                unowned.append({"memory_id": memory_id, "changed": sorted(diff)})
        results.append(
            check(
                "snapshot diff is limited to agent_id/scope_key",
                changed_only_target and not missing and bool(snapshot_rows),
                {
                    "snapshot_rows": len(snapshot_rows),
                    "missing": missing,
                    "unexpected_changes": unowned,
                },
            )
        )
        results.append(
            check(
                "snapshot owner/status preserved",
                all(
                    current.get(str(row["id"]), {}).get("user_id") == row["user_id"]
                    and current.get(str(row["id"]), {}).get("status") == row["status"]
                    for row in snapshot_rows
                )
                if snapshot_rows
                else False,
                {"snapshot_rows": len(snapshot_rows)},
            )
        )
        summary = {
            "active_total": active_total,
            "legacy_rows": legacy,
            "conflicted": len(conflicted),
            "settings": settings,
            "snapshot": str(snapshot_path) if snapshot_path else None,
            "active_by_agent": active,
        }
        return results, summary
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default="/data/platform.db")
    parser.add_argument("--report-dir", default=None)
    parser.add_argument("--snapshot", default=None, help="pre-migration snapshot JSON")
    parser.add_argument("--skip-qdrant", action="store_true")
    args = parser.parse_args(argv)

    db_path = Path(args.db)
    report_dir = Path(args.report_dir) if args.report_dir else Path(__file__).resolve().parents[2] / "reports" / "rag-delivery"
    snapshot_path = Path(args.snapshot) if args.snapshot else latest_snapshot(report_dir)

    checks, summary = production_checks(db_path, snapshot_path)

    snapshot_rows = (
        json.loads(snapshot_path.read_text(encoding="utf-8"))["rows"]
        if snapshot_path and snapshot_path.exists()
        else []
    )
    memory_ids = [str(row["id"]) for row in snapshot_rows]

    with tempfile.TemporaryDirectory(prefix="memory-verify-") as workdir:
        temp_db = Path(workdir) / "platform-copy.db"
        copy_database(db_path, temp_db)
        temp_conn = sqlite3.connect(temp_db)
        temp_conn.row_factory = sqlite3.Row
        try:
            insert_synthetic_rows(temp_conn)
            checks.extend(asyncio.run(run_retrieval_matrix(temp_db, temp_conn)))
            checks.extend(asyncio.run(run_retrieval_service_checks(temp_db, temp_conn)))
        finally:
            temp_conn.close()

    qdrant_result: dict[str, Any]
    generation = active_memory_generation(db_path)
    if args.skip_qdrant or not memory_ids:
        qdrant_result = {"skipped": True}
    elif generation is None:
        qdrant_result = {"skipped": False, "error": "no active memory index generation"}
    else:
        qdrant_result = asyncio.run(qdrant_audit(generation, memory_ids))

    if not qdrant_result.get("skipped"):
        points = qdrant_result.get("points_for_ids")
        points = points if isinstance(points, list) else []
        checks.append(
            check(
                "Qdrant payload audit (informational; reindex required)",
                True,
                {
                    "points_found": len(points),
                    "payload_agents": sorted(
                        {str(item.get("agent_id")) for item in points if isinstance(item, dict)}
                    ),
                    "total_points": qdrant_result.get("total_points"),
                    "error": qdrant_result.get("error"),
                },
            )
        )

    failed = [item for item in checks if not item["ok"]]
    report = {
        "task": "memory-legacy-scope-migration-verify",
        "generated_at": datetime.now(UTC).isoformat(),
        "database": str(db_path),
        "sqlite_authoritative": True,
        "reindex_required": True,
        "reindex_note": (
            "migrated rows keep index_status='pending'; Qdrant payloads only change "
            "when the memory index job runs (W2). Until then semantic candidates "
            "cannot include them, while SQLite keyword recall already uses the new scope."
        ),
        "summary": summary,
        "checks": checks,
        "failed": failed,
        "qdrant": qdrant_result,
    }
    report_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    report_path = report_dir / f"{REPORT_PREFIX}-{stamp}.json"
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps({"checks": len(checks), "failed": len(failed), "report": str(report_path)}))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
