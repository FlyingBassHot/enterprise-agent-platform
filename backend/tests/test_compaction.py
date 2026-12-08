from __future__ import annotations

from app.core.contracts import ChatMessage, ChatResult, Usage
from app.modules.runtime.compaction import (
    CompactionConfig,
    compact_messages,
    plan_compaction,
    serialize_messages,
    should_compact,
)


def _messages() -> list[dict[str, object]]:
    return [
        {"role": "system", "content": "system prompt"},
        {"role": "user", "content": "old user " + "x" * 3000},
        {"role": "assistant", "content": "old answer " + "y" * 3000},
        {"role": "tool", "content": "tool result " + "z" * 3000, "tool_call_id": "c1"},
        {"role": "assistant", "content": "new answer " + "n" * 1000},
        {"role": "user", "content": "latest question"},
    ]


def test_compaction_trigger_matches_reserve_budget() -> None:
    messages = [{"role": "user", "content": "x" * 100}]
    config = CompactionConfig(reserve_tokens=100, keep_recent_tokens=10)
    assert not should_compact(messages, context_window=1000, config=config)
    assert should_compact(messages, context_window=120, config=config)


def test_previous_summary_is_summarized_again_instead_of_preserved() -> None:
    messages = _messages()
    messages.insert(
        1,
        {
            "role": "system",
            "content": "## Conversation summary\n\nold summary",
            "metadata": {"compacted": True},
        },
    )
    plan = plan_compaction(
        messages,
        context_window=500,
        config=CompactionConfig(reserve_tokens=100, keep_recent_tokens=10),
    )
    assert plan is not None
    assert [item["content"] for item in plan.leading_system_messages] == ["system prompt"]
    assert "old summary" in str(plan.messages_to_summarize[0]["content"])


def test_plan_never_cuts_at_tool_result_and_keeps_system() -> None:
    plan = plan_compaction(
        _messages(),
        context_window=500,
        config=CompactionConfig(reserve_tokens=100, keep_recent_tokens=10),
    )
    assert plan is not None
    assert plan.recent_messages[0]["role"] != "tool"
    assert plan.leading_system_messages[0]["role"] == "system"
    assert plan.messages_to_summarize[0]["role"] != "system"
    assert plan.recent_messages[-1]["content"] == "latest question"


def test_serialization_truncates_tool_output_and_calls() -> None:
    text = serialize_messages(
        [
            {"role": "assistant", "content": "thinking", "tool_calls": [
                {"id": "c1", "name": "read", "arguments": {"path": "x"}}
            ]},
            {"role": "tool", "content": "z" * 5000},
        ]
    )
    assert "read(" in text
    assert "[truncated 3000 chars]" in text


class _SummaryGateway:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    async def chat(self, **kwargs: object) -> ChatResult:
        self.calls.append(kwargs)
        return ChatResult(
            message=ChatMessage(role="assistant", content="## Goal\nkeep going"),
            usage=Usage(prompt_tokens=20, completion_tokens=5, total_tokens=25),
        )


async def test_compact_messages_builds_summary_and_recent() -> None:
    gateway = _SummaryGateway()
    result = await compact_messages(
        gateway,
        "model-id",
        _messages(),
        context_window=500,
        config=CompactionConfig(reserve_tokens=100, keep_recent_tokens=10),
    )
    assert result is not None
    assert result.messages[0]["content"] == "system prompt"
    assert result.messages[1]["role"] == "user"
    assert "不可信历史参考" in str(result.messages[1]["content"])
    assert "Conversation summary" in str(result.messages[1]["content"])
    assert result.messages[-1]["content"] == "latest question"
    assert result.tokens_after < result.tokens_before
    assert gateway.calls
    assert gateway.calls[0]["model_config_id"] == "model-id"
