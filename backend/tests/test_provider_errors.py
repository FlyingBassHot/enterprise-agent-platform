from __future__ import annotations

import httpx

from app.core.exceptions import ProviderFailureKind
from app.infrastructure.model_gateway.openai_compatible import (
    _http_failure,
    _transport_failure,
)


def test_http_statuses_map_to_typed_provider_failures() -> None:
    rate = _http_failure(429, "slow down", {"retry-after": "2"})
    assert rate.kind is ProviderFailureKind.RATE_LIMIT
    assert rate.retryable is True
    assert rate.retry_after_ms == 2000

    auth = _http_failure(401, "bad key", {})
    assert auth.kind is ProviderFailureKind.AUTHENTICATION
    assert auth.retryable is False

    overflow = _http_failure(400, "maximum context length exceeded", {})
    assert overflow.kind is ProviderFailureKind.CONTEXT_OVERFLOW
    assert overflow.retryable is False

    internal = _http_failure(503, "overloaded", {})
    assert internal.kind is ProviderFailureKind.PROVIDER_INTERNAL
    assert internal.retryable is True

    quota = _http_failure(
        400, '{"error":{"code":"insufficient_quota","message":"no quota"}}', {}
    )
    assert quota.kind is ProviderFailureKind.QUOTA
    assert quota.retryable is False

    context = _http_failure(
        400,
        '{"error":{"code":"context_length_exceeded","message":"too long"}}',
        {},
    )
    assert context.kind is ProviderFailureKind.CONTEXT_OVERFLOW


def test_transport_failures_are_typed() -> None:
    timeout = _transport_failure(httpx.ReadTimeout("timed out"))
    assert timeout.kind is ProviderFailureKind.TIMEOUT
    assert timeout.retryable is True

    dropped = _transport_failure(
        httpx.RemoteProtocolError(
            "peer closed connection without sending complete message body "
            "(incomplete chunked read)"
        )
    )
    assert dropped.kind is ProviderFailureKind.INCOMPLETE_STREAM
    assert dropped.classification == "incomplete-stream"
    assert dropped.retryable is True
