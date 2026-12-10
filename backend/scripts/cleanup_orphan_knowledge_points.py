#!/usr/bin/env python3
"""Find and delete knowledge Qdrant points whose SQL document no longer exists.

Deletion jobs now remove Qdrant points, but points orphaned before that fix
remain in the active knowledge collection. This script reports them and deletes
them only with ``--apply``; dry-run is the default.

Modes:

* ``--document-id`` (or no mode: the known production orphan) reports every
  point of that document in the active knowledge generation;
* ``--scan`` walks the whole active knowledge collection and reports point
  groups whose ``document_id`` is absent from the ``documents`` table.

Only the active knowledge generation's physical collection is touched. A
document that still exists in SQL is refused unless ``--force``, so an operator
cannot accidentally strip a live document's points.

Usage::

    docker compose exec backend python scripts/cleanup_orphan_knowledge_points.py
    docker compose exec backend python scripts/cleanup_orphan_knowledge_points.py --scan
    docker compose exec backend python scripts/cleanup_orphan_knowledge_points.py \
        --scan --apply

    # host / uv
    cd backend && uv run python scripts/cleanup_orphan_knowledge_points.py --scan
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import select

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import app.infrastructure.database.registry  # noqa: E402,F401  (register tables)
from app.core.config import get_settings  # noqa: E402
from app.infrastructure.database.session import get_session_factory  # noqa: E402
from app.modules.knowledge.models import Document  # noqa: E402
from app.modules.retrieval.generations import IndexGenerationService  # noqa: E402

DEFAULT_ORPHAN_DOCUMENT_ID = "5fa8aa57-5f48-44aa-8005-5d55bfa03e97"
SQL_BATCH_SIZE = 500


def _document_filter(document_id: str) -> dict[str, Any]:
    return {"must": [{"key": "document_id", "match": {"value": document_id}}]}


async def _scroll_pages(
    client: httpx.AsyncClient,
    collection: str,
    query_filter: dict[str, Any] | None,
    *,
    limit: int,
):
    offset: Any = None
    while True:
        body: dict[str, Any] = {
            "limit": limit,
            "with_payload": True,
            "with_vector": False,
        }
        if query_filter is not None:
            body["filter"] = query_filter
        if offset is not None:
            body["offset"] = offset
        response = await client.post(
            f"/collections/{collection}/points/scroll", json=body
        )
        response.raise_for_status()
        result = dict((response.json() or {}).get("result") or {})
        points = list(result.get("points") or [])
        yield points
        offset = result.get("next_page_offset")
        if offset is None or not points:
            return


async def _collect(
    client: httpx.AsyncClient,
    collection: str,
    query_filter: dict[str, Any] | None,
    *,
    limit: int,
) -> tuple[int, dict[str, dict[str, Any]]]:
    """Return (scanned points, per-document summary)."""

    scanned = 0
    documents: dict[str, dict[str, Any]] = {}
    async for page in _scroll_pages(client, collection, query_filter, limit=limit):
        for point in page:
            scanned += 1
            payload = dict(point.get("payload") or {})
            document_id = str(payload.get("document_id") or "")
            if not document_id:
                continue
            entry = documents.setdefault(
                document_id,
                {
                    "document_id": document_id,
                    "points": 0,
                    "versions": set(),
                    "sample_point_ids": [],
                },
            )
            entry["points"] += 1
            version = payload.get("content_version")
            if version is not None:
                entry["versions"].add(version)
            if len(entry["sample_point_ids"]) < 5:
                entry["sample_point_ids"].append(str(point.get("id", "")))
    for entry in documents.values():
        entry["versions"] = sorted(entry["versions"])
    return scanned, documents


async def _existing_document_ids(db, ids: list[str]) -> set[str]:
    existing: set[str] = set()
    for start in range(0, len(ids), SQL_BATCH_SIZE):
        batch = ids[start : start + SQL_BATCH_SIZE]
        if not batch:
            continue
        existing.update(
            (await db.scalars(select(Document.id).where(Document.id.in_(batch)))).all()
        )
    return existing


async def _run(args: argparse.Namespace) -> int:
    settings = get_settings()
    if not (settings.qdrant_url or "").strip():
        print(json.dumps({"status": "error", "error": "APP_QDRANT_URL is empty"}))
        return 1
    headers = {"Content-Type": "application/json"}
    if settings.qdrant_api_key:
        headers["api-key"] = settings.qdrant_api_key
    factory = get_session_factory()
    async with factory() as db:
        generation = await IndexGenerationService(
            db, settings=settings, index=None
        ).active_for_kind("knowledge")
        if generation is None:
            print(
                json.dumps(
                    {"status": "error", "error": "no active knowledge generation"}
                )
            )
            return 1
        mode = "scan" if args.scan else "document_id"
        document_id = None if args.scan else (args.document_id or DEFAULT_ORPHAN_DOCUMENT_ID)
        query_filter = None if args.scan else _document_filter(document_id or "")
        async with httpx.AsyncClient(
            base_url=(settings.qdrant_url or "").rstrip("/"),
            headers=headers,
            timeout=max(1.0, float(settings.qdrant_timeout_seconds)),
        ) as client:
            scanned, documents = await _collect(
                client,
                generation.physical_collection,
                query_filter,
                limit=max(1, args.limit),
            )
            if args.scan:
                existing = await _existing_document_ids(db, list(documents))
                targets = [
                    entry
                    for doc_id, entry in documents.items()
                    if doc_id not in existing
                ]
                document_exists = None
            else:
                entry = documents.get(document_id or "")
                document_exists = bool(
                    await db.scalar(
                        select(Document.id).where(Document.id == (document_id or ""))
                    )
                )
                targets = [entry] if entry is not None else []
            targets.sort(key=lambda item: (-int(item["points"]), item["document_id"]))
            target_points = sum(int(item["points"]) for item in targets)
            if (
                not args.scan
                and document_exists
                and targets
                and args.apply
                and not args.force
            ):
                print(
                    json.dumps(
                        {
                            "status": "error",
                            "error": "document still exists in SQL; pass --force to delete its points",
                            "document_id": document_id,
                            "points": target_points,
                        }
                    )
                )
                return 1
            deleted_points = 0
            if args.apply:
                for target in targets:
                    response = await client.post(
                        f"/collections/{generation.physical_collection}/points/delete",
                        params={"wait": "true"},
                        json={"filter": _document_filter(target["document_id"])},
                    )
                    response.raise_for_status()
                    deleted_points += int(target["points"])
    payload = {
        "status": "ok",
        "mode": mode,
        "dry_run": not args.apply,
        "document_id": document_id,
        "document_exists_in_sql": document_exists,
        "collection": generation.collection,
        "generation": generation.generation,
        "physical_collection": generation.physical_collection,
        "scanned_points": scanned,
        "target_documents": len(targets),
        "target_points": target_points,
        "deleted_documents": len(targets) if args.apply else 0,
        "deleted_points": deleted_points,
        "targets": targets,
    }
    print(json.dumps(payload, indent=2))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--document-id",
        default=None,
        help=(
            "report one document's points (default when neither mode is given: "
            f"{DEFAULT_ORPHAN_DOCUMENT_ID})"
        ),
    )
    parser.add_argument(
        "--scan",
        action="store_true",
        help="report every knowledge point whose document_id has no SQL row",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="actually delete the reported points (default: dry-run)",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="allow --apply for a document that still exists in SQL",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=256,
        help="Qdrant scroll page size (default 256)",
    )
    args = parser.parse_args()
    if args.scan and args.document_id:
        parser.error("--scan and --document-id are mutually exclusive")
    try:
        return asyncio.run(_run(args))
    except httpx.HTTPError as exc:
        print(
            json.dumps(
                {
                    "status": "error",
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
