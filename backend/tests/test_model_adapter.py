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


async def test_health_rejects_html(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = _provider(
        monkeypatch,
        FakeResponse(content_type="text/html", body="<html>New API</html>"),
    )

    ok, message = await provider.health()

    assert ok is False
    assert "non-JSON" in message
