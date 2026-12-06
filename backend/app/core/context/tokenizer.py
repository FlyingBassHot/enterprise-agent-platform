"""Deterministic, conservative token estimation.

No external tokenizer is used: budgets must be reproducible across providers and
test runs. The estimate deliberately over-counts rather than under-counts:

* every non-ASCII character (CJK, kana, full-width forms, emoji) costs 1 token;
* ASCII non-whitespace costs 1 token per 4 characters, rounded up per bucket;
* ASCII whitespace costs 1 token per 4 characters, rounded up per bucket;
* each message adds a fixed wrapper overhead of 4 tokens;
* ``tool_calls`` / ``function_call`` payloads are serialized and counted.

Empty text costs 0 tokens.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from typing import Any

MESSAGE_OVERHEAD_TOKENS = 4
CHARS_PER_TOKEN = 4


def count_tokens(text: str | None) -> int:
    """Estimate the token cost of ``text``; empty or missing text is 0."""
    if not text:
        return 0

    ascii_visible = 0
    whitespace = 0
    wide = 0
    for char in text:
        if char.isspace():
            whitespace += 1
        elif char.isascii():
            ascii_visible += 1
        else:
            wide += 1

    return (
        (ascii_visible + CHARS_PER_TOKEN - 1) // CHARS_PER_TOKEN
        + (whitespace + CHARS_PER_TOKEN - 1) // CHARS_PER_TOKEN
        + wide
    )


def _count_payload(payload: Any) -> int:
    if payload is None:
        return 0
    if isinstance(payload, str):
        return count_tokens(payload)
    return count_tokens(json.dumps(payload))


def count_message_tokens(message: Mapping[str, Any]) -> int:
    """Estimate a chat message including its protocol wrapper."""
    total = MESSAGE_OVERHEAD_TOKENS + _count_payload(message.get("content"))
    for key in ("tool_calls", "function_call"):
        payload = message.get(key)
        if payload:
            total += _count_payload(payload)
    return total


def count_messages_tokens(messages: Iterable[Mapping[str, Any]]) -> int:
    """Estimate the total token cost of a message sequence."""
    return sum(count_message_tokens(message) for message in messages)
