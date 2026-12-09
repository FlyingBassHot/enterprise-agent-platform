from __future__ import annotations

import asyncio
import hashlib
import math
import random
import re
import time
from collections.abc import Sequence
from typing import Any, Protocol

import httpx

from app.core.config import Settings, get_settings
from app.core.exceptions import ValidationError

_TOKEN = re.compile(r"[a-z0-9]+|[\u3400-\u9fff]", re.IGNORECASE)
_HASH_PROVIDERS = {"hash", "local", "deterministic"}
_HTTP_PROVIDERS = {"openai", "openai_compatible", "http"}
_RETRYABLE_STATUS = {408, 409, 425, 429, 500, 502, 503, 504}


class EmbeddingProvider(Protocol):
    name: str
    dimension: int
    index_version: str
    semantic: bool

    async def embed(self, texts: Sequence[str]) -> list[list[float]]: ...

    async def health(self) -> dict[str, Any]: ...


def _normalize(vector: list[float]) -> list[float]:
    norm = math.sqrt(math.fsum(value * value for value in vector))
    if norm == 0.0:
        return vector
    return [round(value / norm, 8) for value in vector]


def _retry_after_seconds(response: httpx.Response, attempt: int, backoff: float) -> float:
    raw = response.headers.get("retry-after")
    if raw:
        try:
            return max(0.0, float(raw))
        except ValueError:
            pass
    delay = backoff * (2**attempt)
    return min(8.0, delay + random.uniform(0, backoff))


class HashEmbeddingProvider:
    """Deterministic offline embedding using signed sha256 token/trigram hashing.

    This is a *development/test* fallback. It is not a semantic model and must
    not be selected silently in production (see ``Settings`` validation).
    """

    semantic = False

    def __init__(
        self,
        dimension: int = 384,
        name: str | None = None,
        index_version: str = "1",
    ) -> None:
        if dimension <= 0:
            raise ValidationError("Embedding dimension must be positive")
        self.dimension = dimension
        self.name = name or f"hash-{dimension}"
        self.index_version = index_version or "1"

    def _hash(self, token: str) -> tuple[int, float]:
        digest = hashlib.sha256(token.encode("utf-8")).digest()
        index = int.from_bytes(digest[:4], "big") % self.dimension
        sign = 1.0 if digest[4] & 1 == 0 else -1.0
        return index, sign

    def _embed_one(self, text: str) -> list[float]:
        vector = [0.0] * self.dimension
        lowered = (text or "").lower()
        for word in _TOKEN.findall(lowered):
            index, sign = self._hash(f"w:{word}")
            vector[index] += sign * 1.0
            if len(word) >= 3 and not ("\u3400" <= word <= "\u9fff"):
                padded = f" {word} "
                for offset in range(len(padded) - 2):
                    trigram = padded[offset : offset + 3]
                    index, sign = self._hash(f"t:{trigram}")
                    vector[index] += sign * 0.5
        return _normalize(vector)

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._embed_one(text) for text in texts]

    async def health(self) -> dict[str, Any]:
        return {
            "ok": True,
            "provider": "hash",
            "semantic": False,
            "model": self.name,
            "dimension": self.dimension,
            "warning": "deterministic hash embeddings are a dev/test fallback",
        }


class OpenAICompatibleEmbeddingProvider:
    """OpenAI-compatible embeddings endpoint with batching, retry and probing."""

    semantic = True

    def __init__(
        self,
        *,
        base_url: str | None,
        api_key: str | None,
        model: str,
        dimension: int = 384,
        timeout: float = 30.0,
        index_version: str = "1",
        batch_size: int = 32,
        max_input_chars: int = 8000,
        max_retries: int = 2,
        retry_backoff: float = 0.5,
        max_concurrency: int = 4,
        enforce_dimension: bool = True,
    ) -> None:
        if not base_url:
            raise ValidationError(
                "embedding_base_url is required when embedding_provider=openai_compatible"
            )
        if not model:
            raise ValidationError("embedding_model is required for the embeddings provider")
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key or ""
        self.name = model
        self.dimension = dimension
        self.timeout = max(1.0, float(timeout))
        self.index_version = index_version or "1"
        self.batch_size = max(1, int(batch_size))
        self.max_input_chars = max(1, int(max_input_chars))
        self.max_retries = max(0, int(max_retries))
        self.retry_backoff = max(0.0, float(retry_backoff))
        self.max_concurrency = max(1, int(max_concurrency))
        self.enforce_dimension = enforce_dimension

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def _batches(self, texts: Sequence[str]) -> list[list[str]]:
        clipped = [str(text or "")[: self.max_input_chars] for text in texts]
        return [
            clipped[offset : offset + self.batch_size]
            for offset in range(0, len(clipped), self.batch_size)
        ]

    async def _embed_batch(
        self, client: httpx.AsyncClient, batch: Sequence[str]
    ) -> list[list[float]]:
        last_error = ""
        for attempt in range(self.max_retries + 1):
            try:
                response = await client.post(
                    f"{self.base_url}/embeddings",
                    headers=self._headers(),
                    json={"model": self.name, "input": list(batch)},
                )
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                # Exception text can embed the provider URL; keep only the class.
                last_error = type(exc).__name__
                if attempt >= self.max_retries:
                    break
                await asyncio.sleep(self.retry_backoff * (2**attempt))
                continue

            if response.status_code in _RETRYABLE_STATUS and attempt < self.max_retries:
                await asyncio.sleep(
                    _retry_after_seconds(response, attempt, self.retry_backoff)
                )
                last_error = f"HTTP {response.status_code}"
                continue
            if response.status_code >= 400:
                raise ValidationError(
                    f"Embedding provider returned {response.status_code}: "
                    f"{response.text[:300]}"
                )
            payload = response.json()
            vectors = [item["embedding"] for item in payload.get("data", [])]
            if len(vectors) != len(batch):
                raise ValidationError(
                    "Embedding provider returned an unexpected number of vectors"
                )
            normalized = [
                _normalize([float(value) for value in vector]) for vector in vectors
            ]
            for vector in normalized:
                if not vector:
                    raise ValidationError("Embedding provider returned an empty vector")
                if (
                    self.enforce_dimension
                    and self.dimension > 0
                    and len(vector) != self.dimension
                ):
                    raise ValidationError(
                        "Embedding dimension mismatch: provider returned "
                        f"{len(vector)} values but default_embedding_dim={self.dimension}; "
                        "align the configured dimension with the model and rebuild the index",
                        details={
                            "returned_dimension": len(vector),
                            "configured_dimension": self.dimension,
                        },
                    )
            if normalized:
                self.dimension = len(normalized[0])
            return normalized

        raise ValidationError(
            f"Embedding provider unavailable after {self.max_retries + 1} attempts "
            f"({last_error or 'unknown error'}); check the configured provider without "
            "logging its URL or key"
        )

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        batches = self._batches(texts)
        semaphore = asyncio.Semaphore(self.max_concurrency)

        async def run(batch: Sequence[str]) -> list[list[float]]:
            async with semaphore:
                return await self._embed_batch(client, batch)

        async with httpx.AsyncClient(timeout=self.timeout) as client:
            results = await asyncio.gather(*(run(batch) for batch in batches))
        return [vector for batch in results for vector in batch]

    async def health(self) -> dict[str, Any]:
        started = time.perf_counter()
        try:
            vectors = await self.embed(["retrieval health check"])
        except Exception as exc:  # noqa: BLE001 - surfaced to the operator
            return {
                "ok": False,
                "provider": "openai_compatible",
                "semantic": True,
                "model": self.name,
                "dimension": self.dimension,
                "latency_ms": round((time.perf_counter() - started) * 1000, 2),
                # Never echo the provider URL/key from transport exceptions.
                "error": type(exc).__name__,
            }
        return {
            "ok": bool(vectors),
            "provider": "openai_compatible",
            "semantic": True,
            "model": self.name,
            "dimension": self.dimension,
            "latency_ms": round((time.perf_counter() - started) * 1000, 2),
        }


def create_embedding_provider(settings: Settings | None = None) -> EmbeddingProvider:
    resolved = settings or get_settings()
    provider = (resolved.embedding_provider or "hash").strip().lower()
    index_version = resolved.embedding_index_version or "1"
    if provider in _HASH_PROVIDERS:
        if not resolved.embedding_allow_hash_in_production and resolved.env not in {
            "dev",
            "test",
        }:
            raise ValidationError(
                "The deterministic hash embedding provider is disabled outside dev/test; "
                "configure a semantic embedding endpoint or set "
                "APP_EMBEDDING_ALLOW_HASH_IN_PRODUCTION=true explicitly"
            )
        dimension = resolved.default_embedding_dim
        return HashEmbeddingProvider(
            dimension=dimension,
            name=resolved.embedding_model or None,
            index_version=index_version,
        )
    if provider in _HTTP_PROVIDERS:
        return OpenAICompatibleEmbeddingProvider(
            base_url=resolved.embedding_base_url,
            api_key=resolved.embedding_api_key,
            model=resolved.embedding_model,
            dimension=resolved.default_embedding_dim,
            timeout=resolved.embedding_timeout_seconds,
            index_version=index_version,
            batch_size=resolved.embedding_batch_size,
            max_input_chars=resolved.embedding_max_input_chars,
            max_retries=resolved.embedding_max_retries,
            retry_backoff=resolved.embedding_retry_backoff_seconds,
            max_concurrency=resolved.embedding_max_concurrency,
            enforce_dimension=resolved.embedding_enforce_dimension,
        )
    raise ValidationError(f"Unsupported embedding provider: {resolved.embedding_provider}")


__all__ = [
    "EmbeddingProvider",
    "HashEmbeddingProvider",
    "OpenAICompatibleEmbeddingProvider",
    "create_embedding_provider",
]
