from __future__ import annotations

import json
from datetime import datetime

import pytest

from app.core.context import (
    BudgetReport,
    ContextBundle,
    ContextEngine,
    ContextInspector,
    ContextItem,
    ContextRequest,
    ModelProfile,
    count_message_tokens,
    count_messages_tokens,
    count_tokens,
    merge_items,
)
from app.core.context.merger import apply_source_limits


def make_item(
    item_id: str,
    *,
    source: str = "memory",
    tokens: int = 10,
    priority: int = 0,
    relevance: float = 0.0,
    pinned: bool = False,
    reference_id: str | None = None,
    content: str | None = None,
) -> ContextItem:
    return ContextItem(
        id=item_id,
        source=source,
        content=content if content is not None else f"content of {item_id}",
        token_count=tokens,
        priority=priority,
        relevance=relevance,
        pinned=pinned,
        reference_id=reference_id,
    )


def make_request(
    candidates: list[ContextItem] | None = None,
    *,
    profile: ModelProfile | None = None,
    mandatory: list[dict] | None = None,
    tools: list[dict] | None = None,
    soft_limits: dict[str, int] | None = None,
    execution_id: str | None = None,
) -> ContextRequest:
    return ContextRequest(
        model=profile or ModelProfile(),
        mandatory_messages=mandatory or [],
        candidates=candidates or [],
        tools=tools or [],
        citations=[],
        source_soft_limits=soft_limits,
        execution_id=execution_id,
    )


# ---------------------------------------------------------------- tokenizer


def test_count_tokens_cjk_ascii_and_whitespace() -> None:
    assert count_tokens("") == 0
    assert count_tokens(None) == 0
    assert count_tokens("abcd") == 1
    assert count_tokens("abcde") == 2
    assert count_tokens("    ") == 1
    assert count_tokens("你好世界") == 4
    assert count_tokens("日本語のテキスト") == 8
    # CJK is never cheaper than 1 token per character.
    assert count_tokens("你好abcd") == 2 + 1


def test_count_message_tokens_adds_overhead_and_tool_calls() -> None:
    plain = {"role": "user", "content": "hello"}
    assert count_message_tokens(plain) == 4 + count_tokens("hello") == 6

    empty = {"role": "system", "content": ""}
    assert count_message_tokens(empty) == 4

    with_tools = {
        "role": "assistant",
        "content": "",
        "tool_calls": [{"id": "call-1", "function": {"name": "lookup", "arguments": "{}"}}],
    }
    assert count_message_tokens(with_tools) > 4
    assert count_messages_tokens([plain, with_tools]) == (
        count_message_tokens(plain) + count_message_tokens(with_tools)
    )
    assert count_messages_tokens([]) == 0


def test_context_item_fills_token_count() -> None:
    item = ContextItem(id="a", source="memory", content="你好世界")
    assert item.token_count == 4

    explicit = ContextItem(id="b", source="memory", content="你好世界", token_count=99)
    assert explicit.token_count == 99


# ------------------------------------------------------------------ budget


def test_budget_formula_and_report_shape() -> None:
    profile = ModelProfile(
        model="test-model",
        context_window=32768,
        max_output_tokens=8192,
        safety_margin=2048,
    )
    tools = [
        {
            "type": "function",
            "function": {"name": "lookup", "description": "Look something up"},
        }
    ]
    request = make_request(
        [make_item("m1", tokens=100)],
        profile=profile,
        mandatory=[{"role": "system", "content": "be helpful"}],
        tools=tools,
    )
    report, injected = ContextEngine().budget_manager.allocate(request)

    assert report.hard_input_limit == 32768 - 8192 - 2048
    assert report.input_target == 16000
    assert report.mandatory_tokens == count_messages_tokens(request.mandatory_messages)
    assert report.protocol_overhead == count_tokens(
        json.dumps(tools)
    )
    assert report.remaining == (
        report.input_target - report.mandatory_tokens - report.protocol_overhead
    )
    assert report.model == "test-model"
    assert report.reserved_output == 8192
    assert report.safety_margin == 2048
    assert report.cache_hit is False
    assert report.retrieval_latency_ms == 0.0

    assert [item.id for item in injected] == ["m1"]
    assert report.injected == {"memory": 100}
    assert report.allocated == {"memory": 100}
    assert report.dropped == {}
    assert report.candidate_items == 1
    assert report.injected_items == 1
    assert report.compressed_before_tokens == 100
    assert report.compressed_after_tokens == 100

    row = report.items[0]
    assert set(row) == {"id", "source", "tokens", "priority", "relevance", "injected"}
    assert row["injected"] is True


def test_input_target_override_and_zero_window() -> None:
    profile = ModelProfile(
        context_window=32768,
        max_output_tokens=8192,
        safety_margin=2048,
        input_target=4000,
    )
    report, _ = ContextEngine().budget_manager.allocate(
        make_request(profile=profile)
    )
    assert report.input_target == 4000

    tiny = ModelProfile(context_window=1000, max_output_tokens=800, safety_margin=500)
    report, _ = ContextEngine().budget_manager.allocate(make_request(profile=tiny))
    assert report.hard_input_limit == 0
    assert report.input_target == 0


def test_mandatory_over_hard_limit_warns_and_is_not_truncated() -> None:
    profile = ModelProfile(context_window=2000, max_output_tokens=1000, safety_margin=500)
    mandatory = [{"role": "user", "content": "x" * 10000}]
    request = make_request(profile=profile, mandatory=mandatory)
    report, injected = ContextEngine().budget_manager.allocate(request)

    assert report.hard_input_limit == 500
    assert report.input_target == 500
    assert report.mandatory_tokens > report.hard_input_limit
    assert report.remaining < 0
    assert any("hard input limit" in warning for warning in report.warnings)
    assert injected == []

    bundle = ContextEngine().build(request)
    assert len(bundle.messages) == 1
    assert bundle.messages[0]["content"] == "x" * 10000


def test_pinned_item_exceeding_soft_limit_is_injected() -> None:
    request = make_request(
        [
            make_item("pinned-memory", source="memory", tokens=20, pinned=True),
            make_item("other-memory", source="memory", tokens=2, priority=9),
        ],
        soft_limits={"memory": 10},
    )
    report, injected = ContextEngine().budget_manager.allocate(request)

    assert [item.id for item in injected] == ["pinned-memory"]
    assert report.injected == {"memory": 20}
    assert report.dropped == {"memory": 2}
    assert any("soft limit" in warning for warning in report.warnings)
    assert any("pinned" in warning for warning in report.warnings)


def test_source_soft_limit_drops_low_priority_items() -> None:
    request = make_request(
        [
            make_item("k1", source="knowledge", tokens=8, priority=5),
            make_item("k2", source="knowledge", tokens=8, priority=4),
            make_item("k3", source="knowledge", tokens=8, priority=3),
            make_item("h1", source="history", tokens=4, priority=1),
        ],
        soft_limits={"knowledge": 10},
    )
    report, injected = ContextEngine().budget_manager.allocate(request)

    assert [item.id for item in injected] == ["k1", "h1"]
    assert report.injected["knowledge"] == 8
    assert report.allocated["knowledge"] == 24
    assert report.dropped["knowledge"] == 16
    assert report.injected["history"] == 4
    assert report.candidate_items == 4
    assert report.injected_items == 2
    injected_rows = {row["id"]: row["injected"] for row in report.items}
    assert injected_rows == {"k1": True, "k2": False, "k3": False, "h1": True}


def test_global_target_limits_non_pinned_items() -> None:
    profile = ModelProfile(
        context_window=1000,
        max_output_tokens=500,
        safety_margin=100,
        input_target=100,
    )
    request = make_request(
        [
            make_item("big", source="knowledge", tokens=95, priority=1),
            make_item("small", source="skill", tokens=10, priority=2),
        ],
        profile=profile,
    )
    report, injected = ContextEngine().budget_manager.allocate(request)

    assert [item.id for item in injected] == ["small"]
    assert sum(report.injected.values()) <= report.input_target - report.protocol_overhead


# ---------------------------------------------------------------- merging


def test_merge_dedupes_reference_id_and_prefers_better_item() -> None:
    low = make_item("low", tokens=10, priority=1, relevance=0.2, reference_id="doc-1")
    high = make_item("high", tokens=9, priority=5, relevance=0.9, reference_id="doc-1")
    other = make_item("other", tokens=5, reference_id="doc-2")

    merged = merge_items([low, high, other])
    assert [item.id for item in merged] == ["high", "other"]


def test_merge_dedupes_normalized_content() -> None:
    spaced = make_item("a", content="hello   world\n", priority=1)
    plain = make_item("b", content="hello world", priority=2)
    merged = merge_items([spaced, plain])
    assert [item.id for item in merged] == ["b"]


def test_merge_sorts_pinned_then_priority_relevance_tokens_and_limits() -> None:
    pinned = make_item("pinned", pinned=True, priority=0)
    high = make_item("high", priority=9, relevance=0.1)
    better_relevance = make_item("better-relevance", priority=9, relevance=0.8)
    cheaper = make_item("cheaper", priority=9, relevance=0.8, tokens=3)

    merged = merge_items([high, cheaper, better_relevance, pinned])
    assert [item.id for item in merged] == ["pinned", "cheaper", "better-relevance", "high"]

    assert [item.id for item in merge_items([high, pinned], limit=1)] == ["pinned"]
    assert merge_items([high, pinned], limit=0) == []


def test_apply_source_limits_keeps_pinned() -> None:
    items = [
        make_item("p", source="memory", tokens=20, pinned=True),
        make_item("m", source="memory", tokens=5),
        make_item("k", source="knowledge", tokens=50),
    ]
    kept = apply_source_limits(items, {"memory": 10, "knowledge": 10})
    assert [item.id for item in kept] == ["p", "k"] or [item.id for item in kept] == ["p"]


# --------------------------------------------------------------- inspector


def test_inspector_default_keeps_no_content_and_no_item_rows() -> None:
    inspector = ContextInspector()
    report, _ = ContextEngine().budget_manager.allocate(
        make_request([make_item("m1", tokens=4, content="private memory text")])
    )
    inspector.record("exec-1", report)

    stored = inspector.get("exec-1")
    assert stored is not None
    assert stored.items == []
    serialized = json.dumps(stored.model_dump())
    assert "private memory text" not in serialized
    assert '"content"' not in serialized
    assert stored.injected == {"memory": 4}

    inspector.record("exec-2", report, detail=True)
    detailed = inspector.get("exec-2")
    assert detailed is not None
    assert len(detailed.items) == 1
    assert detailed.items[0]["injected"] is True


def test_inspector_recent_summary_and_ring_capacity() -> None:
    inspector = ContextInspector()
    assert inspector.summary() == {
        "executions": 0,
        "total_input_tokens": 0,
        "total_saved_tokens": 0,
        "avg_candidates": 0.0,
        "avg_injected": 0.0,
        "last_updated_at": None,
    }

    for index in range(ContextInspector.max_entries + 3):
        report, _ = ContextEngine().budget_manager.allocate(
            make_request([make_item(f"m{index}", tokens=5)])
        )
        report.warnings.append(str(index))
        inspector.record(f"exec-{index}", report)

    assert len(inspector.recent(limit=1000)) == ContextInspector.max_entries
    newest = inspector.recent(limit=2)
    assert newest[0].warnings == [str(ContextInspector.max_entries + 2)]
    assert newest[1].warnings == [str(ContextInspector.max_entries + 1)]
    assert inspector.get("exec-0") is None
    assert inspector.get("missing") is None

    summary = inspector.summary()
    assert summary["executions"] == ContextInspector.max_entries
    assert summary["total_input_tokens"] > 0
    assert summary["total_saved_tokens"] == 0
    assert summary["avg_candidates"] == 1.0
    assert summary["avg_injected"] == 1.0
    assert isinstance(summary["last_updated_at"], str)
    datetime.fromisoformat(summary["last_updated_at"])


# ------------------------------------------------------------------ engine


def test_engine_build_assembles_messages_and_report() -> None:
    mandatory = [
        {"role": "system", "content": "kernel"},
        {"role": "user", "content": "hi"},
    ]
    candidate = make_item(
        "mem-1",
        source="memory",
        tokens=3,
        priority=2,
        relevance=0.5,
        reference_id="ref-1",
        content="likes tea",
    )
    tools = [{"type": "function", "function": {"name": "lookup"}}]
    citations = [{"id": "K1", "source": "doc"}]
    request = ContextRequest(
        model=ModelProfile(model="m"),
        mandatory_messages=mandatory,
        candidates=[candidate],
        tools=tools,
        citations=citations,
    )

    inspector = ContextInspector()
    engine = ContextEngine(inspector=inspector)
    bundle = engine.build(request)

    assert isinstance(bundle, ContextBundle)
    assert isinstance(bundle.report, BudgetReport)
    assert bundle.messages[:2] == mandatory
    assert len(bundle.messages) == 3
    injected_message = bundle.messages[2]
    assert injected_message["role"] == "system"
    assert injected_message["content"] == "likes tea"
    assert injected_message["metadata"] == {"source": "memory", "reference_id": "ref-1"}
    assert bundle.tools == tools
    assert bundle.citations == citations
    assert [item.id for item in bundle.items] == ["mem-1"]
    assert bundle.report.candidate_items == 1
    assert bundle.report.injected_items == 1
    assert bundle.report.injected == {"memory": 3}

    # The request itself is not mutated.
    assert len(mandatory) == 2

    stored = inspector.get("default")
    assert stored is not None
    assert stored.model == "m"


def test_engine_uses_execution_id_for_inspector() -> None:
    inspector = ContextInspector()
    engine = ContextEngine(inspector=inspector)
    engine.build(make_request([make_item("m1")], execution_id="exec-42"))

    assert inspector.get("exec-42") is not None
    assert inspector.get("default") is None


def test_engine_without_inspector_does_not_record() -> None:
    engine = ContextEngine()
    bundle = engine.build(make_request([make_item("m1", tokens=1)]))
    assert bundle.report.injected == {"memory": 1}
    assert engine.inspector is None


def test_engine_from_settings_returns_engine() -> None:
    engine = ContextEngine.from_settings()
    assert isinstance(engine, ContextEngine)
    assert engine.settings is not None
    assert engine.inspector is not None


def test_model_profile_and_request_defaults() -> None:
    profile = ModelProfile()
    assert profile.model == "unknown"
    assert profile.context_window == 32768
    assert profile.max_output_tokens == 8192
    assert profile.safety_margin == 2048
    assert profile.input_target is None

    request = ContextRequest(model=profile, mandatory_messages=[])
    assert request.candidates == []
    assert request.tools == []
    assert request.citations == []
    assert request.source_soft_limits is None
    assert request.execution_id is None


def test_inspector_rejects_nonpositive_capacity() -> None:
    with pytest.raises(ValueError):
        ContextInspector(max_entries=0)
