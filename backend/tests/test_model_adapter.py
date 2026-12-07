from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest

from app.core.contracts import ChatMessage, ModelConfigResolver
from app.core.exceptions import ModelError
from app.infrastructure.model_gateway.openai_compatible import OpenAICompatibleProvider


class FakeResponse:
    def __init__(
        self,
        *,
        status_code: int = 200,
        content_type: str = "application/json",
        body: str = "",
        payload: dict[str, Any] | None = None,
        lines: tuple[str, ...] = (),
    ) -> None:
        self.status_code = status_code
        self.headers = {"content-type": content_type}
        self._body = body.encode()
        self._payload = payload
        self._lines = lines

    @property
    def text(self) -> str:
        return self._body.decode(errors="replace")

    async def aread(self) -> bytes:
        return self._body

    def json(self) -> dict[str, Any]:
        if self._payload is None:
            raise ValueError("no json payload")
        return self._payload

    async def aiter_lines(self) -> AsyncIterator[str]:
        for line in self._lines:
            yield line


class FakeClient:
    def __init__(self, response: FakeResponse) -> None:
        self.response = response

    async def __aenter__(self) -> FakeClient:
        return self

    async def __aexit__(self, *exc: object) -> bool:
        return False

    async def post(self, *args: Any, **kwargs: Any) -> FakeResponse:
        return self.response

    async def get(self, *args: Any, **kwargs: Any) -> FakeResponse:
        return self.response

    def stream(self, *args: Any, **kwargs: Any) -> StreamContext:
        return StreamContext(self.response)


class StreamContext:
    def __init__(self, response: FakeResponse) -> None:
        self.response = response

    async def __aenter__(self) -> FakeResponse:
        return self.response

    async def __aexit__(self, *exc: object) -> bool:
        return False


def _provider(monkeypatch: pytest.MonkeyPatch, response: FakeResponse) -> OpenAICompatibleProvider:
    provider = OpenAICompatibleProvider(
        ModelConfigResolver(model="test-model", base_url="http://llm.test/v1")
    )
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda *args, **kwargs: FakeClient(response),
    )
    return provider


MESSAGES = [ChatMessage(role="user", content="hello")]


async def test_chat_rejects_html_before_parsing(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = _provider(
        monkeypatch,
        FakeResponse(content_type="text/html; charset=utf-8", body="<html>login</html>"),
    )

    with pytest.raises(ModelError, match="instead of JSON"):
        await provider.chat(MESSAGES)


async def test_stream_rejects_non_sse_response(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = _provider(
        monkeypatch,
        FakeResponse(content_type="text/html; charset=utf-8", body="<html>login</html>"),
    )

    with pytest.raises(ModelError, match="instead of an SSE stream"):
        async for _event in provider.stream_chat(MESSAGES):
            pass


async def test_stream_rejects_empty_event_stream(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = _provider(
        monkeypatch,
        FakeResponse(content_type="text/event-stream", lines=()),
    )

    with pytest.raises(ModelError, match="no data events"):
        async for _event in provider.stream_chat(MESSAGES):
            pass


async def test_stream_yields_content_and_usage(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = _provider(
        monkeypatch,
        FakeResponse(
            content_type="text/event-stream",
            lines=(
                'data: {"choices": [{"delta": {"content": "po"}}]}',
                'data: {"choices": [{"delta": {"content": "ng"}, "finish_reason": "stop"}]}',
                'data: {"usage": {"prompt_tokens": 2, "completion_tokens": 2, '
                '"total_tokens": 4}, "choices": []}',
                "data: [DONE]",
            ),
        ),
    )

    events = [event async for event in provider.stream_chat(MESSAGES)]

    assert "".join(event.content for event in events if event.kind == "delta") == "pong"
    done = next(event for event in events if event.kind == "done")
    assert done.finish_reason == "stop"
    assert done.usage.prompt_tokens == 2
    assert done.usage.completion_tokens == 2
    assert done.usage.total_tokens == 4


async def test_stream_keeps_reasoning_out_of_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = _provider(
        monkeypatch,
        FakeResponse(
            content_type="text/event-stream",
            lines=(
                'data: {"choices": [{"delta": {"reasoning_content": "think "}}]}',
                'data: {"choices": [{"delta": {"reasoning_content": "harder"}}]}',
                'data: {"choices": [{"delta": {"content": "answer"}}]}',
                'data: {"choices": [{"delta": {"tool_calls": [{"index": 0, '
                '"id": "call_1", "function": {"name": "echo", '
                '"arguments": "{\\"value\\": 1}"}}]}}]}',
                'data: {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]}',
                "data: [DONE]",
            ),
        ),
    )

    events = [event async for event in provider.stream_chat(MESSAGES)]

    assert "".join(event.content for event in events if event.kind == "thinking") == (
        "think harder"
    )
    assert "".join(event.content for event in events if event.kind == "delta") == "answer"
    call = next(event for event in events if event.kind == "tool_call")
    assert call.tool_call is not None
    assert call.tool_call.name == "echo"
    assert call.tool_call.arguments == {"value": 1}
    assert events[-1].kind == "done"
    assert events[-1].finish_reason == "tool_calls"


async def test_chat_captures_reasoning_without_mixing_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = _provider(
        monkeypatch,
        FakeResponse(
            payload={
                "choices": [
                    {
                        "message": {
                            "content": "final answer",
                            "reasoning_content": "private trace",
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3},
            }
        ),
    )

    result = await provider.chat(MESSAGES)

    assert result.message.content == "final answer"
    assert result.reasoning == "private trace"


async def test_health_rejects_html(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = _provider(
        monkeypatch,
        FakeResponse(content_type="text/html", body="<html>New API</html>"),
    )

    ok, message = await provider.health()

    assert ok is False
    assert "non-JSON" in message


async def test_stream_estimates_usage_when_provider_omits_it(monkeypatch) -> None:
    provider = _provider(
        monkeypatch,
        FakeResponse(
            content_type="text/event-stream",
            lines=(
                'data: {"choices": [{"delta": {"content": "hello world"}}]}',
                'data: {"choices": [{"delta": {}, "finish_reason": "stop"}]}',
                "data: [DONE]",
            ),
        ),
    )

    events = [event async for event in provider.stream_chat(MESSAGES)]
    done = next(event for event in events if event.kind == "done")
    assert done.usage.prompt_tokens > 0
    assert done.usage.completion_tokens > 0
    assert done.usage.total_tokens == (
        done.usage.prompt_tokens + done.usage.completion_tokens
    )


async def test_non_stream_uses_configured_reasoning_field(monkeypatch) -> None:
    provider = _provider(
        monkeypatch,
        FakeResponse(
            payload={
                "choices": [
                    {
                        "message": {
                            "content": "answer",
                            "reasoning": "private trace",
                        },
                        "finish_reason": "stop",
                    }
                ]
            }
        ),
    )
    provider.resolved = provider.resolved.model_copy(
        update={"reasoning_field": "reasoning"}
    )

    result = await provider.chat(MESSAGES)

    assert result.message.content == "answer"
    assert result.reasoning == "private trace"


def test_payload_sends_thinking_budget_only_for_configured_field() -> None:
    provider = OpenAICompatibleProvider(
        ModelConfigResolver(
            model="test-model",
            base_url="http://llm.test/v1",
            thinking_budget_field="thinking_budget",
        )
    )
    payload = provider._payload(
        MESSAGES, (), None, None, stream=False, thinking_budget_tokens=2048
    )
    assert payload["thinking_budget"] == 2048

    unconfigured = OpenAICompatibleProvider(
        ModelConfigResolver(model="test-model", base_url="http://llm.test/v1")
    )
    other = unconfigured._payload(
        MESSAGES, (), None, None, stream=False, thinking_budget_tokens=2048
    )
    assert "thinking_budget" not in other


async def test_chat_extracts_think_tags_from_content(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = _provider(
        monkeypatch,
        FakeResponse(
            payload={
                "choices": [
                    {
                        "message": {"content": "\x3cthink\x3e先想一下\x3c/think\x3e答案"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            }
        ),
    )
    provider.resolved.thinking_format = "think_tags"

    result = await provider.chat(MESSAGES)

    assert result.message.content == "答案"
    assert result.reasoning == "先想一下"


async def test_unterminated_think_tag_is_not_visible(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = _provider(
        monkeypatch,
        FakeResponse(
            payload={
                "choices": [
                    {
                        "message": {"content": "answer " + chr(60) + "think" + chr(62) + "secret"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            }
        ),
    )
    provider.resolved.thinking_format = "think_tags"

    result = await provider.chat(MESSAGES)

    assert result.message.content == "answer"
    assert result.reasoning == "secret"


async def test_stream_extracts_split_think_tags(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = _provider(
        monkeypatch,
        FakeResponse(
            content_type="text/event-stream",
            lines=(
                'data: {\"choices\": [{\"delta\": {\"content\": \"\u003cthi\"}}]}',
                'data: {\"choices\": [{\"delta\": {\"content\": \"nk\u003eplan\u003c/think\u003ehello\"}}]}',
                'data: {"choices": [{"delta": {}, "finish_reason": "stop"}]}',
                "data: [DONE]",
            ),
        ),
    )
    provider.resolved.thinking_format = "think_tags"

    events = [event async for event in provider.stream_chat(MESSAGES)]

    assert "".join(event.content for event in events if event.kind == "thinking") == "plan"
    assert "".join(event.content for event in events if event.kind == "delta") == "hello"


async def test_chat_extracts_anthropic_thinking_blocks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = _provider(
        monkeypatch,
        FakeResponse(
            payload={
                "choices": [
                    {
                        "message": {
                            "content": [
                                {"type": "text", "text": "答案"},
                                {"type": "thinking", "thinking": "先分析"},
                            ]
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            }
        ),
    )
    provider.resolved.thinking_format = "anthropic_thinking"

    result = await provider.chat(MESSAGES)

    assert result.message.content == "答案"
    assert result.reasoning == "先分析"


async def test_stream_extracts_anthropic_thinking_delta(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = _provider(
        monkeypatch,
        FakeResponse(
            content_type="text/event-stream",
            lines=(
                'data: {"choices": [{"delta": {"thinking": "plan"}}]}',
                'data: {"choices": [{"delta": {"content": "hello"}}]}',
                'data: {"choices": [{"delta": {}, "finish_reason": "stop"}]}',
                "data: [DONE]",
            ),
        ),
    )
    provider.resolved.thinking_format = "anthropic_thinking"

    events = [event async for event in provider.stream_chat(MESSAGES)]

    assert "".join(event.content for event in events if event.kind == "thinking") == "plan"
    assert "".join(event.content for event in events if event.kind == "delta") == "hello"


async def test_chat_extracts_anthropic_tool_use_blocks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = _provider(
        monkeypatch,
        FakeResponse(
            payload={
                "choices": [
                    {
                        "message": {
                            "content": [
                                {"type": "text", "text": "checking"},
                                {
                                    "type": "tool_use",
                                    "id": "toolu_1",
                                    "name": "platform_read_file",
                                    "input": {"path": "notes.txt"},
                                },
                            ]
                        },
                        "finish_reason": "tool_calls",
                    }
                ],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            }
        ),
    )
    provider.resolved.thinking_format = "anthropic_thinking"

    result = await provider.chat(MESSAGES)

    assert result.message.content == "checking"
    assert result.message.tool_calls[0].id == "toolu_1"
    assert result.message.tool_calls[0].name == "platform_read_file"
    assert result.message.tool_calls[0].arguments == {"path": "notes.txt"}


def test_payload_merges_safe_local_request_body() -> None:
    provider = OpenAICompatibleProvider(
        ModelConfigResolver(
            model="qwen3-local",
            base_url="http://llm.test/v1",
            extra={
                "request_body": {
                    "chat_template_kwargs": {"enable_thinking": True},
                    "max_tokens": 1,
                }
            },
        )
    )
    payload = provider._payload(MESSAGES, (), None, 2048, stream=False)

    assert payload["chat_template_kwargs"] == {"enable_thinking": True}
    assert payload["max_tokens"] == 2048
