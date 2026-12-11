"""Embedding provider adapts to a provider's per-request input limit."""

from __future__ import annotations

import json

import httpx

from app.modules.knowledge.embeddings import OpenAICompatibleEmbeddingProvider

VECTOR = [1.0, 0.0, 0.0, 0.0]


def _provider(handler, *, batch_size: int) -> OpenAICompatibleEmbeddingProvider:
    return OpenAICompatibleEmbeddingProvider(
        base_url="http://fake.local/v1",
        api_key="test-key",
        model="test-embedding",
        dimension=len(VECTOR),
        batch_size=batch_size,
        max_retries=0,
        transport=httpx.MockTransport(handler),
    )


async def test_provider_stated_limit_splits_batch_and_is_adopted() -> None:
    sizes: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        inputs = json.loads(request.content)["input"]
        sizes.append(len(inputs))
        if len(inputs) > 20:
            return httpx.Response(
                400,
                json={
                    "error": {
                        "message": (
                            "Value error, batch size is invalid, it should not be "
                            "larger than 20.: input.contents"
                        )
                    }
                },
            )
        return httpx.Response(
            200, json={"data": [{"embedding": VECTOR} for _ in inputs]}
        )

    provider = _provider(handler, batch_size=32)
    vectors = await provider.embed([f"text-{index}" for index in range(25)])

    assert len(vectors) == 25
    assert vectors[0] == VECTOR
    assert sizes == [25, 20, 5]
    assert provider.batch_size == 20


async def test_unparsable_batch_error_halves_until_accepted() -> None:
    sizes: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        inputs = json.loads(request.content)["input"]
        sizes.append(len(inputs))
        if len(inputs) > 10:
            return httpx.Response(400, json={"error": {"message": "batch size is too large"}})
        return httpx.Response(
            200, json={"data": [{"embedding": VECTOR} for _ in inputs]}
        )

    provider = _provider(handler, batch_size=25)
    vectors = await provider.embed([f"text-{index}" for index in range(25)])

    assert len(vectors) == 25
    assert max(sizes) == 25
    assert sizes.count(25) == 1
    assert provider.batch_size <= 12
