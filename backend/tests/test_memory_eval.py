from __future__ import annotations

from pathlib import Path

import pytest

from app.core.config import get_settings
from app.modules.memory import service as memory_service
from scripts.memory_eval import (
    DEFAULT_THRESHOLDS,
    ScriptedMemoryGateway,
    render_markdown,
    run_evaluation,
)


async def test_memory_eval_uses_temp_db_isolates_users_and_passes_baseline(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    global_calls: list[object] = []

    def fail_global_session_factory(*args: object, **kwargs: object) -> object:
        global_calls.append((args, kwargs))
        raise AssertionError("global session factory must not be used by memory_eval")

    monkeypatch.setattr(
        memory_service, "get_session_factory", fail_global_session_factory
    )
    db_path = tmp_path / "memory-eval.db"

    report = await run_evaluation(db_path=db_path)

    assert global_calls == []
    assert report["database"] == {
        "path": str(db_path.resolve()),
        "temporary": True,
        "production": False,
    }
    assert db_path.exists()
    assert str(db_path.resolve()) != get_settings().database_url.split("///")[-1]

    assert report["passed"] is True, report["failures"]
    extraction = report["extraction"]
    assert extraction["precision"] >= 0.99
    assert extraction["recall"] >= 0.99
    assert extraction["f1"] >= 0.99
    assert extraction["dedupe_rate"] >= 0.99
    assert extraction["stored_facts"] == extraction["expected_facts"]

    retrieval = report["retrieval"]
    assert retrieval["k"] == 5
    assert retrieval["mean_recall_at_k"] >= 0.99
    assert (
        retrieval["mean_precision_at_k"]
        >= DEFAULT_THRESHOLDS["retrieval_precision_at_k"]
    )

    assert report["profile"]["coverage"] >= 0.99
    assert report["profile"]["covered_topics"] == report["profile"]["expected_topics"]

    isolation = report["isolation"]
    assert isolation["leakage"] == 0
    assert isolation["leaked_markers"] == []
    assert isolation["empty_user"]["context_chars"] == 0
    assert isolation["empty_user"]["profile_chars"] == 0

    cost = report["cost"]
    assert cost["max_context_chars"] <= DEFAULT_THRESHOLDS["max_context_chars"]
    assert cost["max_estimated_tokens"] <= DEFAULT_THRESHOLDS["max_avg_tokens"]

    markdown = render_markdown(report)
    assert "PASS" in markdown
    assert "production DB untouched" in markdown
    assert "Cross-user leakage: **0**" in markdown


async def test_memory_eval_thresholds_are_configurable(tmp_path: Path) -> None:
    report = await run_evaluation(
        db_path=tmp_path / "strict-eval.db",
        thresholds={"retrieval_precision_at_k": 0.99},
    )

    assert report["thresholds"]["retrieval_precision_at_k"] == 0.99
    assert report["passed"] is False
    assert any("retrieval_precision_at_k" in item for item in report["failures"])


async def test_memory_eval_gateway_is_pluggable(tmp_path: Path) -> None:
    noise_response = (
        '[{"kind":"fact","content":"一次性噪声事实不应进入长期记忆",'
        '"confidence":0.9}]'
    )

    report = await run_evaluation(
        db_path=tmp_path / "pluggable-eval.db",
        gateway_factory=lambda case: ScriptedMemoryGateway(noise_response),
    )

    extraction = report["extraction"]
    assert extraction["stored_facts"] == 1
    assert extraction["precision"] == 0.0
    assert extraction["recall"] == 0.0
    assert report["passed"] is False
