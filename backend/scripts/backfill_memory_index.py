#!/usr/bin/env python3
"""Backfill ``user_memories.index_status`` for the live memory generation.

The generation rebuild writes Qdrant points but, before the indexer fix, never
moved SQL rows from ``pending`` to ``indexed``. This script queues the durable
``index_rebuild`` job (kind=memory) for the active generation; the worker calls
``MemoryIndexer.rebuild`` which now marks each successfully written row fenced
by ``content_version``/``revision`` and leaves failures pending for retry.

The enqueue is re-entrant: while a backfill is pending/running, repeating the
command returns that job, and a finished run can be queued again.

Usage::

    docker compose exec backend python scripts/backfill_memory_index.py --dry-run
    docker compose exec backend python scripts/backfill_memory_index.py --wait

    # host / uv
    cd backend && uv run python scripts/backfill_memory_index.py --wait
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path
from typing import Any

from sqlalchemy import func, select

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import app.infrastructure.database.registry  # noqa: E402,F401  (register tables)
from app.core.config import get_settings  # noqa: E402
from app.infrastructure.database.session import get_session_factory  # noqa: E402
from app.modules.jobs.constants import TERMINAL_JOB_STATUSES  # noqa: E402
from app.modules.jobs.models import Job  # noqa: E402
from app.modules.jobs.wakeup import wake_jobs  # noqa: E402
from app.modules.memory.models import UserMemory  # noqa: E402
from app.modules.retrieval.generations import IndexGenerationService  # noqa: E402
from app.modules.retrieval.jobs import enqueue_memory_index_rebuild  # noqa: E402


async def _index_status_counts(db: Any) -> list[dict[str, Any]]:
    rows = (
        await db.execute(
            select(
                UserMemory.status,
                UserMemory.index_status,
                func.count(UserMemory.id),
            )
            .group_by(UserMemory.status, UserMemory.index_status)
            .order_by(UserMemory.status, UserMemory.index_status)
        )
    ).all()
    return [
        {"status": status, "index_status": index_status, "count": int(count)}
        for status, index_status, count in rows
    ]


async def _active_generation(db: Any) -> Any:
    settings = get_settings()
    return await IndexGenerationService(
        db, settings=settings, index=None
    ).active_for_kind("memory")


async def _wait_for_job(job_id: str, *, timeout: float, interval: float) -> Job | None:
    deadline = time.monotonic() + max(1.0, timeout)
    factory = get_session_factory()
    while True:
        async with factory() as db:
            job = await db.get(Job, job_id, populate_existing=True)
            if job is not None and job.status in TERMINAL_JOB_STATUSES:
                return job
        if time.monotonic() >= deadline:
            return job if "job" in locals() else None
        await asyncio.sleep(max(0.1, interval))


async def _run(args: argparse.Namespace) -> int:
    factory = get_session_factory()
    async with factory() as db:
        counts_before = await _index_status_counts(db)
        if args.dry_run:
            generation = (
                await IndexGenerationService(
                    db, settings=get_settings(), index=None
                ).get(args.generation_id)
                if args.generation_id
                else await _active_generation(db)
            )
            print(
                json.dumps(
                    {
                        "dry_run": True,
                        "generation": generation.generation if generation else None,
                        "generation_id": generation.id if generation else None,
                        "counts": counts_before,
                    },
                    indent=2,
                )
            )
            return 0
        job = await enqueue_memory_index_rebuild(
            db,
            generation_id=args.generation_id,
            user_id=args.user_id,
            priority=args.priority,
        )
        await db.commit()
        wake_jobs()
        job_id = job.id
        job_status = job.status
        generation = await IndexGenerationService(
            db, settings=get_settings(), index=None
        ).get(job.resource_id)

    payload: dict[str, Any] = {
        "job_id": job_id,
        "status": job_status,
        "generation": generation.generation,
        "generation_id": generation.id,
        "counts_before": counts_before,
    }
    if args.wait:
        finished = await _wait_for_job(
            job_id, timeout=args.timeout, interval=args.interval
        )
        if finished is not None:
            payload["status"] = finished.status
            payload["result"] = finished.result
            payload["error"] = finished.error_message or None
        async with factory() as db:
            payload["counts_after"] = await _index_status_counts(db)
        print(json.dumps(payload, indent=2))
        return 0 if payload.get("status") == "succeeded" else 1

    print(json.dumps(payload, indent=2))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--generation-id",
        default=None,
        help="target memory generation id (default: active memory generation)",
    )
    parser.add_argument(
        "--user-id", default=None, help="only backfill one user's memories"
    )
    parser.add_argument(
        "--priority", type=int, default=0, help="job priority (default 0)"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print the generation and index_status counts without enqueueing",
    )
    parser.add_argument(
        "--wait",
        action="store_true",
        help="poll the durable job until it reaches a terminal status",
    )
    parser.add_argument(
        "--timeout", type=float, default=600.0, help="wait timeout seconds"
    )
    parser.add_argument(
        "--interval", type=float, default=1.0, help="poll interval seconds"
    )
    return asyncio.run(_run(parser.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
