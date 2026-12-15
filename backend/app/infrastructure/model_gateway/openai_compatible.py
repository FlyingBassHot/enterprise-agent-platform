from __future__ import annotations

import json
import re
import time
from collections.abc import AsyncIterator, Sequence
from typing import Any

import httpx

from app.core.context.tokenizer import count_messages_tokens, count_tokens
from app.core.contracts import (
    ChatMessage,
    ChatResult,
    ModelStreamEvent,
    ToolCall,
    ToolSpec,
    Usage,
)
from app.core.exceptions import (
    ModelError,
    ProviderFailure,
    ProviderFailureKind,
)
from app.infrastructure.model_gateway.base import BaseModelProvider

_THINK_BLOCK_RE = re.compile(
    r"<(?:think|thinking)>(.*?)(?:</(?:think|thinking)>|$)", re.S
)
# Conservative fixed allowance for one native image in prompt estimates. Real
# providers tile images; the exact number only affects the fallback usage
# estimate when the provider omits usage data.
VISION_PROMPT_TOKENS_PER_IMAGE = 1024


def _retry_after_ms(headers: Any) -> int | None:
    try:
        value = headers.get("retry-after-ms")
        if value:
            return max(0, int(float(value)))
        retry_after = headers.get("retry-after")
        if retry_after:
            return max(0, int(float(retry_after) * 1000))
    except (TypeError, ValueError):
        pass
    return None


def _http_failure(status: int, body: str, headers: Any) -> ProviderFailure:
    lower = (body or "").lower()
    retry_after = _retry_after_ms(headers)
    code = ""
    try:
        payload = json.loads(body)
        error = payload.get("error") if isinstance(payload, dict) else None
        if isinstance(error, dict):
            code = str(error.get("code") or error.get("type") or "").lower()
        elif isinstance(payload, dict):
            code = str(payload.get("code") or "").lower()
    except (TypeError, ValueError):
        pass
    if code in {"insufficient_quota", "quota_exceeded"}:
        return ProviderFailure(ProviderFailureKind.QUOTA, False, status)
    if code in {"invalid_api_key", "authentication_error", "permission_denied"}:
        return ProviderFailure(ProviderFailureKind.AUTHENTICATION, False, status)
    if code in {"context_length_exceeded", "context_window_exceeded"} or any(
        token in lower for token in ("context length", "context_length", "maximum context", "too long")
    ):
        return ProviderFailure(ProviderFailureKind.CONTEXT_OVERFLOW, False, status)
    if status in {401, 403}:
        return ProviderFailure(ProviderFailureKind.AUTHENTICATION, False, status)
    if status == 429:
        return ProviderFailure(
            ProviderFailureKind.RATE_LIMIT, True, status, retry_after
        )
    if status in {408, 504}:
        return ProviderFailure(ProviderFailureKind.TIMEOUT, True, status, retry_after)
    if status in {500, 502, 503, 529}:
        return ProviderFailure(
            ProviderFailureKind.PROVIDER_INTERNAL, True, status, retry_after
        )
    if status == 413:
        return ProviderFailure(ProviderFailureKind.INVALID_REQUEST, False, status)
    if any(token in lower for token in ("too many images", "too many pdf", "media limit")):
        return ProviderFailure(ProviderFailureKind.INVALID_REQUEST, False, status)
    if status in {400, 422} and any(
        token in lower for token in ("context length", "context_length", "maximum context", "too long")
    ):
        return ProviderFailure(ProviderFailureKind.CONTEXT_OVERFLOW, False, status)
    if status in {400, 422}:
        return ProviderFailure(ProviderFailureKind.INVALID_REQUEST, False, status)
    return ProviderFailure(ProviderFailureKind.UNKNOWN, True, status, retry_after)


def _transport_failure(exc: httpx.HTTPError) -> ProviderFailure:
    message = str(exc).lower()
    if isinstance(exc, httpx.TimeoutException):
        return ProviderFailure(ProviderFailureKind.TIMEOUT, True, operation="read")
    if isinstance(exc, httpx.ConnectError):
        return ProviderFailure(ProviderFailureKind.TRANSPORT, True, operation="connect")
    if isinstance(exc, (httpx.RemoteProtocolError, httpx.ReadError)) or any(
        token in message for token in ("peer closed connection", "incomplete chunked")
    ):
        return ProviderFailure(
            ProviderFailureKind.INCOMPLETE_STREAM,
            True,
            operation="read",
            classification="incomplete-stream",
        )
    return ProviderFailure(ProviderFailureKind.TRANSPORT, True, operation="request")


def _anthropic_parts(raw_message: dict[str, Any], reasoning_field: str) -> tuple[str, str]:
    """Extract text and thinking blocks from Anthropic-style messages."""

    content = raw_message.get("content")
    reasoning = raw_message.get("thinking") or raw_message.get(reasoning_field) or ""
    if not isinstance(content, list):
        return str(content or ""), str(reasoning)
    visible: list[str] = []
    thinking: list[str] = [str(reasoning)] if reasoning else []
    for block in content:
        if not isinstance(block, dict):
            continue
        block_type = str(block.get("type") or "")
        if block_type == "thinking":
            value = block.get("thinking") or block.get("text")
            if value:
                thinking.append(str(value))
        elif block_type in {"text", "output_text"}:
            value = block.get("text")
            if value:
                visible.append(str(value))
    return "".join(visible), "\n".join(item for item in thinking if item)


def _anthropic_tool_calls(raw_message: dict[str, Any]) -> list[ToolCall]:
    """Extract tool_use blocks from an Anthropic-style content array."""

    content = raw_message.get("content")
    if not isinstance(content, list):
        return []
    calls: list[ToolCall] = []
    for index, block in enumerate(content):
        if not isinstance(block, dict) or block.get("type") != "tool_use":
            continue
        name = str(block.get("name") or "").strip()
        if not name:
            continue
        arguments = block.get("input")
        if isinstance(arguments, str):
            arguments = _parse_arguments(arguments)
        if not isinstance(arguments, dict):
            arguments = {}
        calls.append(
            ToolCall(
                id=str(block.get("id") or f"toolu_{index}"),
                name=name,
                arguments=arguments,
            )
        )
    return calls


def _normalize_system_messages(
    messages: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Fold every system message into one leading system message.

    Qwen/llama.cpp Jinja chat templates reject any system message that is not
    ``messages[0]`` with HTTP 500 ("System message must be at the beginning").
    The runtime injects transient platform/plan/memory blocks as trailing
    system messages, so merge them here at the wire boundary.
    """

    system_parts: list[str] = []
    rest: list[dict[str, Any]] = []
    for message in messages:
        if message.get("role") != "system":
            rest.append(message)
            continue
        content = message.get("content")
        if isinstance(content, str):
            text = content
        elif content is None:
            text = ""
        else:
            text = json.dumps(content, ensure_ascii=False, default=str)
        if text.strip():
            system_parts.append(text)
    if not system_parts:
        return rest
    return [{"role": "system", "content": "\n\n".join(system_parts)}, *rest]


def _split_think_tags(text: str) -> tuple[str, str]:
    """Return (visible content, reasoning) for inline think-tag dialects.

    An unterminated opening tag is treated as reasoning to its end, never as
    visible content: a truncated model stream must not leak private reasoning.
    """

    visible: list[str] = []
    reasoning: list[str] = []
    position = 0
    for match in _THINK_BLOCK_RE.finditer(text):
        visible.append(text[position : match.start()])
        reasoning.append(match.group(1).strip())
        position = match.end()
    visible.append(text[position:])
    return "".join(visible).strip(), "\n".join(item for item in reasoning if item)




class _ThinkTagStream:
    """Incremental splitter for inline think tags across stream chunks."""

    _OPEN_TAGS = ("<think>", "<thinking>")
    _CLOSE_TAGS = ("</think>", "</thinking>")

    def __init__(self) -> None:
        self.buffer = ""
        self.in_think = False

    @staticmethod
    def _suffix_len(text: str, tags: tuple[str, ...]) -> int:
        keep = 0
        for tag in tags:
            for size in range(1, len(tag)):
                if text.endswith(tag[:size]):
                    keep = max(keep, size)
        return keep

    def feed(self, text: str) -> list[tuple[str, str]]:
        self.buffer += text
        events: list[tuple[str, str]] = []
        while self.buffer:
            tags = self._CLOSE_TAGS if self.in_think else self._OPEN_TAGS
            positions = [
                (self.buffer.find(tag), tag)
                for tag in tags
                if self.buffer.find(tag) >= 0
            ]
            if positions:
                index, tag = min(positions, key=lambda item: item[0])
                before = self.buffer[:index]
                if before:
                    events.append(("thinking" if self.in_think else "delta", before))
                self.buffer = self.buffer[index + len(tag) :]
                self.in_think = not self.in_think
                continue
            keep = self._suffix_len(self.buffer, tags)
            emit = self.buffer[:-keep] if keep else self.buffer
            if emit:
                events.append(("thinking" if self.in_think else "delta", emit))
                self.buffer = self.buffer[-keep:] if keep else ""
            break
        return events

    def flush(self) -> list[tuple[str, str]]:
        if not self.buffer:
            return []
        event = ("thinking" if self.in_think else "delta", self.buffer)
        self.buffer = ""
        return [event]


class OpenAICompatibleProvider(BaseModelProvider):
    """vLLM / LiteLLM / OpenAI-compatible `/chat/completions` client."""

    def _url(self, suffix: str) -> str:
        base = (self.resolved.base_url or "").rstrip("/")
        if not base:
            raise ModelError("模型服务商的 base_url 未配置")
        return f"{base}/{suffix}"

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key and self.api_key != "not-needed":
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def _payload(
        self,
        messages: Sequence[ChatMessage],
        tools: Sequence[ToolSpec],
        temperature: float | None,
        max_tokens: int | None,
        stream: bool,
        reasoning_effort: str | None = None,
        thinking_budget_tokens: int | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.resolved.model,
            "messages": _normalize_system_messages(
                [message.to_provider() for message in messages]
            ),
            "temperature": (
                self.resolved.temperature if temperature is None else temperature
            ),
            "max_tokens": self.resolved.max_tokens if max_tokens is None else max_tokens,
            "top_p": self.resolved.top_p,
            "stream": stream,
        }
        if stream and bool(self.resolved.extra.get("stream_usage", True)):
            payload["stream_options"] = {"include_usage": True}
        effort = reasoning_effort or self.resolved.extra.get("reasoning_effort")
        if effort:
            payload["reasoning_effort"] = str(effort)
        budget_field = self.resolved.thinking_budget_field
        if thinking_budget_tokens and budget_field:
            payload[budget_field] = int(thinking_budget_tokens)
        if tools:
            payload["tools"] = [tool.to_provider() for tool in tools]
            payload["tool_choice"] = "auto"
        # Local vLLM/Qwen deployments often need provider-specific request
        # fields (for example chat_template_kwargs). Model admins can supply a
        # bounded request_body object, but it can never replace protocol fields.
        request_body = self.resolved.extra.get("request_body")
        if isinstance(request_body, dict):
            forbidden = {
                "model",
                "messages",
                "temperature",
                "max_tokens",
                "top_p",
                "stream",
                "stream_options",
                "tools",
                "tool_choice",
            }
            for key, value in request_body.items():
                if isinstance(key, str) and key not in forbidden:
                    payload[key] = value
        return payload

    async def chat(
        self,
        messages: Sequence[ChatMessage],
        tools: Sequence[ToolSpec] = (),
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
        reasoning_effort: str | None = None,
        thinking_budget_tokens: int | None = None,
    ) -> ChatResult:
        payload = self._payload(
            messages, tools, temperature, max_tokens, stream=False,
            reasoning_effort=reasoning_effort,
            thinking_budget_tokens=thinking_budget_tokens,
        )
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=10.0)) as client:
                response = await client.post(
                    self._url("chat/completions"), json=payload, headers=self._headers()
                )
        except httpx.HTTPError as exc:
            raise ModelError(
                f"模型请求失败：{exc}", failure=_transport_failure(exc)
            ) from exc
        if response.status_code >= 400:
            body = response.text[:500]
            raise ModelError(
                f"模型服务商返回 {response.status_code}：{body}",
                failure=_http_failure(response.status_code, body, response.headers),
            )
        content_type = _content_type(response)
        if not _is_json(content_type):
            raise ModelError(
                "模型服务商返回的内容类型为 "
                f"{content_type or '未知'}，并非 JSON："
                f"{response.text[:300]}",
                failure=ProviderFailure(ProviderFailureKind.INVALID_REQUEST, False),
            )
        data = response.json()
        try:
            choice = data["choices"][0]
            raw_message = choice.get("message") or {}
        except (KeyError, IndexError, TypeError) as exc:
            raise ModelError(
                "模型服务商返回了无法识别的响应内容",
                failure=ProviderFailure(ProviderFailureKind.UNKNOWN, True),
            ) from exc
        reasoning_field = self.resolved.reasoning_field or "reasoning_content"
        tool_calls: list[ToolCall] = []
        for index, call in enumerate(raw_message.get("tool_calls") or []):
            function = call.get("function") or {}
            tool_calls.append(
                ToolCall(
                    id=call.get("id") or f"call_{index}",
                    name=function.get("name") or "",
                    arguments=_parse_arguments(function.get("arguments")),
                )
            )
        raw_content = str(raw_message.get("content") or "")
        reasoning = str(raw_message.get(reasoning_field) or "")
        if self.resolved.thinking_format == "think_tags":
            raw_content, tag_reasoning = _split_think_tags(raw_content)
            if tag_reasoning:
                reasoning = "\n".join(item for item in (reasoning, tag_reasoning) if item)
        elif self.resolved.thinking_format == "anthropic_thinking" or isinstance(
            raw_message.get("content"), list
        ):
            raw_content, reasoning = _anthropic_parts(raw_message, reasoning_field)
        if isinstance(raw_message.get("content"), list):
            known_ids = {call.id for call in tool_calls}
            tool_calls.extend(
                call
                for call in _anthropic_tool_calls(raw_message)
                if call.id not in known_ids
            )
        message = ChatMessage(
            role="assistant",
            content=raw_content,
            tool_calls=[call for call in tool_calls if call.name],
        )
        usage = data.get("usage") or {}
        return ChatResult(
            message=message,
            finish_reason=choice.get("finish_reason") or "stop",
            reasoning=reasoning,
            usage=Usage(
                prompt_tokens=int(usage.get("prompt_tokens") or 0),
                completion_tokens=int(usage.get("completion_tokens") or 0),
                total_tokens=int(usage.get("total_tokens") or 0),
            ),
        )

    async def stream_chat(
        self,
        messages: Sequence[ChatMessage],
        tools: Sequence[ToolSpec] = (),
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
        reasoning_effort: str | None = None,
        thinking_budget_tokens: int | None = None,
    ) -> AsyncIterator[ModelStreamEvent]:
        payload = self._payload(
            messages, tools, temperature, max_tokens, stream=True,
            reasoning_effort=reasoning_effort,
            thinking_budget_tokens=thinking_budget_tokens,
        )
        tool_calls: dict[int, dict[str, str]] = {}
        think_parser = (
            _ThinkTagStream()
            if self.resolved.thinking_format == "think_tags"
            else None
        )
        usage = Usage()
        # Image data URIs are huge but cost roughly one fixed budget per image;
        # never feed base64 bytes into the text token estimator.
        estimated_prompt = count_messages_tokens(
            [
                message.model_dump(exclude_none=True, exclude={"images"})
                for message in messages
            ]
        ) + sum(
            VISION_PROMPT_TOKENS_PER_IMAGE
            for message in messages
            for _image in message.images
        ) + count_tokens(
            json.dumps([tool.to_provider() for tool in tools], ensure_ascii=False, default=str)
        )
        estimated_completion = 0
        finish_reason = "stop"
        saw_data = False
        saw_choice = False
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(300.0, connect=10.0)) as client:
                async with client.stream(
                    "POST", self._url("chat/completions"), json=payload, headers=self._headers()
                ) as response:
                    if response.status_code >= 400:
                        body = (await response.aread()).decode(errors="replace")
                        raise ModelError(
                            f"模型服务商返回 {response.status_code}：{body[:500]}",
                            failure=_http_failure(
                                response.status_code, body, response.headers
                            ),
                        )
                    content_type = _content_type(response)
                    if "text/event-stream" not in content_type:
                        body = (await response.aread()).decode(errors="replace")
                        raise ModelError(
                            "模型服务商返回的内容类型为 "
                            f"{content_type or '未知'}，并非 "
                            f"SSE 流：{body[:300]}",
                            failure=ProviderFailure(
                                ProviderFailureKind.INCOMPLETE_STREAM,
                                True,
                                classification="incomplete-stream",
                            ),
                        )
                    async for line in response.aiter_lines():
                        line = line.strip()
                        if not line.startswith("data:"):
                            continue
                        data = line[5:].strip()
                        saw_data = True
                        if data == "[DONE]":
                            break
                        try:
                            chunk = json.loads(data)
                        except ValueError:
                            continue
                        if isinstance(chunk, dict) and chunk.get("error"):
                            raise ModelError(
                                f"模型服务商流式响应错误：{str(chunk['error'])[:300]}",
                                failure=ProviderFailure(
                                    ProviderFailureKind.PROVIDER_INTERNAL, True
                                ),
                            )
                        if chunk.get("usage"):
                            raw_usage = chunk["usage"]
                            usage = Usage(
                                prompt_tokens=int(raw_usage.get("prompt_tokens") or 0),
                                completion_tokens=int(raw_usage.get("completion_tokens") or 0),
                                total_tokens=int(raw_usage.get("total_tokens") or 0),
                            )
                        choices = chunk.get("choices") or []
                        if not choices:
                            continue
                        saw_choice = True
                        choice = choices[0]
                        finish_reason = choice.get("finish_reason") or finish_reason
                        delta = choice.get("delta") or {}
                        reasoning_field = self.resolved.reasoning_field or "reasoning_content"
                        if self.resolved.thinking_format == "anthropic_thinking":
                            reasoning = delta.get("thinking") or delta.get(reasoning_field)
                        else:
                            reasoning = delta.get(reasoning_field)
                        if reasoning:
                            estimated_completion += max(1, len(str(reasoning)) // 4)
                            yield ModelStreamEvent(kind="thinking", content=str(reasoning))
                        content = delta.get("content")
                        if content:
                            if think_parser is not None:
                                for kind, chunk in think_parser.feed(str(content)):
                                    yield ModelStreamEvent(kind=kind, content=chunk)
                            else:
                                yield ModelStreamEvent(kind="delta", content=str(content))
                            usage.completion_tokens += max(1, len(content) // 4)
                        for raw_call in delta.get("tool_calls") or []:
                            index = int(raw_call.get("index", 0))
                            slot = tool_calls.setdefault(
                                index, {"id": "", "name": "", "arguments": ""}
                            )
                            if raw_call.get("id"):
                                slot["id"] = raw_call["id"]
                            function = raw_call.get("function") or {}
                            if function.get("name"):
                                slot["name"] += function["name"]
                            if function.get("arguments"):
                                slot["arguments"] += function["arguments"]
                                estimated_completion += max(1, len(function["arguments"]) // 4)
        except httpx.HTTPError as exc:
            raise ModelError(
                f"模型流式请求失败：{exc}", failure=_transport_failure(exc)
            ) from exc

        if not saw_data:
            raise ModelError(
                "模型服务商返回了空的流式响应（没有 data 事件）",
                failure=ProviderFailure(
                    ProviderFailureKind.INCOMPLETE_STREAM,
                    True,
                    classification="incomplete-stream",
                ),
            )
        if not saw_choice:
            raise ModelError(
                "模型服务商的流式响应中没有可用的完成选项",
                failure=ProviderFailure(
                    ProviderFailureKind.INCOMPLETE_STREAM,
                    True,
                    classification="incomplete-stream",
                ),
            )

        if think_parser is not None:
            for kind, chunk in think_parser.flush():
                yield ModelStreamEvent(kind=kind, content=chunk)

        for index in sorted(tool_calls):
            slot = tool_calls[index]
            if not slot["name"]:
                continue
            yield ModelStreamEvent(
                kind="tool_call",
                tool_call=ToolCall(
                    id=slot["id"] or f"call_{index}",
                    name=slot["name"],
                    arguments=_parse_arguments(slot["arguments"]),
                ),
            )
        if usage.prompt_tokens == 0:
            usage.prompt_tokens = estimated_prompt
        if usage.completion_tokens == 0:
            usage.completion_tokens = max(1, estimated_completion)
        if usage.total_tokens == 0:
            usage.total_tokens = usage.prompt_tokens + usage.completion_tokens
        yield ModelStreamEvent(kind="done", finish_reason=finish_reason, usage=usage)

    async def probe_metadata(self, timeout: float = 3.0) -> dict[str, Any]:
        """Best-effort GET /models metadata probe for local vLLM deployments."""

        started = time.perf_counter()
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(timeout, connect=min(timeout, 3.0))
            ) as client:
                response = await client.get(self._url("models"), headers=self._headers())
            latency = round((time.perf_counter() - started) * 1000)
            if response.status_code >= 400:
                return {
                    "ok": False,
                    "message": f"HTTP {response.status_code}",
                    "latency_ms": latency,
                }
            if not _is_json(_content_type(response)):
                return {
                    "ok": False,
                    "message": "模型元数据不是 JSON",
                    "latency_ms": latency,
                }
            payload = response.json()
            models = parse_models_list(payload)
            parsed = parse_models_metadata(payload, self.resolved.model)
            if parsed.get("context_window"):
                return {
                    "ok": True,
                    "message": "已读取 vLLM /v1/models 元数据",
                    "latency_ms": latency,
                    "models": models,
                    **parsed,
                }
            return {
                "ok": True,
                "message": "已连接，但模型元数据没有上下文长度",
                "latency_ms": latency,
                "models": models,
            }
        except (httpx.HTTPError, ModelError, TypeError, ValueError) as exc:
            return {
                "ok": False,
                "message": str(exc)[:200],
                "latency_ms": round((time.perf_counter() - started) * 1000),
            }

    async def health(self) -> tuple[bool, str]:
        started = time.perf_counter()
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                response = await client.get(self._url("models"), headers=self._headers())
            latency = round((time.perf_counter() - started) * 1000)
            if response.status_code >= 400:
                return False, f"HTTP {response.status_code}: {response.text[:200]}"
            content_type = _content_type(response)
            if not _is_json(content_type):
                return False, (
                    f"non-JSON response ({content_type or 'unknown'}): "
                    f"{response.text[:200]}"
                )
            return True, f"reachable in {latency}ms"
        except (httpx.HTTPError, ModelError) as exc:
            return False, str(exc)


_CONTEXT_FIELDS = (
    "max_model_len",
    "context_length",
    "max_context_length",
    "context_window",
    "max_input_tokens",
)


def _positive_int(value: Any) -> int | None:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _model_id_matches(candidate: str, model_name: str) -> bool:
    left = candidate.strip().lower()
    right = model_name.strip().lower()
    if not left or not right:
        return False
    if left == right:
        return True
    return left.split("/")[-1] == right.split("/")[-1]


def parse_models_list(payload: Any) -> list[dict[str, str]]:
    """Return ``/v1/models`` entries as ``{id, owned_by}`` pairs."""

    if not isinstance(payload, dict):
        return []
    data = payload.get("data")
    if not isinstance(data, list):
        return []
    models: list[dict[str, str]] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        model_id = str(item.get("id") or "").strip()
        if not model_id:
            continue
        models.append(
            {"id": model_id, "owned_by": str(item.get("owned_by") or "")}
        )
    return models


def parse_models_metadata(payload: Any, model_name: str) -> dict[str, int]:
    """Extract a context window from a /v1/models response.

    Supports vLLM (``max_model_len``), LiteLLM/OpenRouter-style
    ``context_length`` and nested ``model_info``/``meta`` objects. Unknown or
    malformed payloads return an empty dict; probing must never raise.
    """

    if not isinstance(payload, dict):
        return {}
    data = payload.get("data")
    if not isinstance(data, list) or not data:
        return {}
    entries = [item for item in data if isinstance(item, dict)]
    if not entries:
        return {}
    matched = next(
        (item for item in entries if _model_id_matches(str(item.get("id") or ""), model_name)),
        None,
    )
    if matched is None and len(entries) == 1:
        matched = entries[0]
    if matched is None:
        return {}
    sources: list[dict[str, Any]] = [matched, payload]
    for key in ("model_info", "meta"):
        nested = matched.get(key)
        if isinstance(nested, dict):
            sources.append(nested)
    for source in sources:
        for field in _CONTEXT_FIELDS:
            value = _positive_int(source.get(field))
            if value is not None:
                return {"context_window": value}
    return {}


def _content_type(response: Any) -> str:
    raw = response.headers.get("content-type", "")
    return raw.split(";", 1)[0].strip().lower()


def _is_json(content_type: str) -> bool:
    return content_type == "application/json" or content_type.endswith("+json")


def _parse_arguments(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {"value": parsed}
    except (TypeError, ValueError):
        return {"_raw": str(raw)}
