"""Operator-only offline data import and evidence review; never registered as an Agent tool."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "mcp"))


def execute(command: str, filename: Path, data_dir: Path, reviewer: str) -> list | dict:
    if filename.stat().st_size > 5 * 1024 * 1024:
        raise ValueError("Import file exceeds 5 MiB")
    payload = json.loads(filename.read_text(encoding="utf-8"))
    os.environ["POSTGRAD_DATA_DIR"] = str(data_dir.resolve())
    if command == "import-admissions":
        import university_data

        if not isinstance(payload, list) or not 1 <= len(payload) <= 1000:
            raise ValueError("Expect 1..1000 objects containing source, program and record")
        os.environ["POSTGRAD_ALLOW_VERIFIED_WRITE"] = "1"
        return [
            university_data.upsert_verified_record(item["source"], item["program"], item["record"])
            for item in payload
        ]
    if command in {
        "import-programs",
        "import-schools",
        "import-campuses",
        "import-enrollment-plans",
        "import-admission-stats",
    }:
        import university_data

        if not isinstance(payload, dict):
            raise ValueError("Batch import must be an object with source and items")
        source = payload.get("source")
        os.environ["POSTGRAD_ALLOW_VERIFIED_WRITE"] = "1"
        if command == "import-programs":
            return university_data.upsert_programs(payload.get("programs"), source)
        if command == "import-schools":
            return university_data.upsert_schools(payload.get("schools"), source)
        if command == "import-campuses":
            return university_data.upsert_campuses(payload.get("campuses"), source)
        if command == "import-enrollment-plans":
            return university_data.upsert_enrollment_plans(payload.get("plans"), source)
        return university_data.upsert_admission_stats(payload.get("stats"), source)
    import exam_knowledge

    store = exam_knowledge.KnowledgeStore(data_dir / "exam_knowledge.sqlite3")
    store.allow_review = True
    if command == "review-knowledge":
        return store.review_proposals(reviewer=reviewer, decisions=payload)
    if not isinstance(payload, dict):
        raise ValueError("Question import must be a single tool argument object")
    return store.save_verified_question(**payload)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command",
        choices=[
            "import-admissions",
            "import-programs",
            "import-schools",
            "import-campuses",
            "import-enrollment-plans",
            "import-admission-stats",
            "review-knowledge",
            "import-question",
        ],
    )
    parser.add_argument("filename", type=Path)
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data")
    parser.add_argument("--reviewer", default="operator")
    args = parser.parse_args()
    response = execute(args.command, args.filename, args.data_dir, args.reviewer)
    print(json.dumps(response, ensure_ascii=False, indent=2))
    results = response if isinstance(response, list) else [response]
    if any(
        r.get("ok") is False
        or r.get("status") in {"rejected", "storage_error", "disabled", "invalid_request"}
        or r.get("rejected", 0) > 0
        for r in results
    ):
        sys.exit(1)
