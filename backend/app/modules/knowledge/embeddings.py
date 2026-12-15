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
from app.core.logging import get_logger

logger = get_logger(__name__)

_TOKEN = re.compile(r"[a-z0-9]+|[\u3400-\u9fff]", re.IGNORECASE)
_HASH_PROVIDERS = {"hash", "local", "deterministic"}
_HTTP_PROVIDERS = {"openai", "openai_compatible", "http"}
_RETRYABLE_STATUS = {408, 409, 425, 429, 500, 502, 503, 504}
# Providers state their own per-request input limit in some 400 responses, e.g.
# DashScope: "batch size is invalid, it should not be larger than 20".
_BATCH_LIMIT_HINT = re.compile(
    r"batch\s*size[^.]*?larger than\s*(\d+)", re.IGNORECASE | re.DOTALL
)
_BATCH_ERROR_HINT = re.compile(r"batch\s*size", re.IGNORECASE)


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
            raise ValidationError("嵌入维度必须为正数")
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
            "warning": "确定性哈希向量仅供开发/测试兜底使用",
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
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not base_url:
            raise ValidationError(
                "当 embedding_provider=openai_compatible 时，embedding_base_url 不能为空"
            )
        if not model:
            raise ValidationError("嵌入服务商必须配置 embedding_model")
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
        self._transport = transport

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

    def _split_rejected_batch(
        self, batch: Sequence[str], response: httpx.Response
    ) -> list[list[str]] | None:
        """Split a batch the provider rejected for exceeding its input limit.

        Batching is transport-only: embedding each input separately yields the
        same vectors, so adapting the request size never changes semantics.
        The provider's stated limit is adopted for subsequent batches.
        """

        if response.status_code != 400 or len(batch) < 2:
            return None
        text = response.text or ""
        if not _BATCH_ERROR_HINT.search(text):
            return None
        match = _BATCH_LIMIT_HINT.search(text)
        limit = int(match.group(1)) if match else max(1, len(batch) // 2)
        limit = max(1, min(limit, len(batch) - 1))
        if limit < self.batch_size:
            self.batch_size = limit
        logger.warning(
            "embedding provider rejected batch of %s inputs; splitting into batches of %s",
            len(batch),
            limit,
        )
        return [list(batch[offset : offset + limit]) for offset in range(0, len(batch), limit)]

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
                pieces = self._split_rejected_batch(batch, response)
                if pieces is not None:
                    results: list[list[float]] = []
                    for piece in pieces:
                        results.extend(await self._embed_batch(client, piece))
                    return results
                raise ValidationError(
                    f"嵌入服务商返回 {response.status_code}："
                    f"{response.text[:300]}"
                )
            payload = response.json()
            vectors = [item["embedding"] for item in payload.get("data", [])]
            if len(vectors) != len(batch):
                raise ValidationError(
                    "嵌入服务商返回的向量数量不符合预期"
                )
            normalized = [
                _normalize([float(value) for value in vector]) for vector in vectors
            ]
            for vector in normalized:
                if not vector:
                    raise ValidationError("嵌入服务商返回了空向量")
                if (
                    self.enforce_dimension
                    and self.dimension > 0
                    and len(vector) != self.dimension
                ):
                    raise ValidationError(
                        "嵌入维度不匹配：服务商返回 "
                        f"{len(vector)} 个值，但配置维度={self.dimension}；"
                        "请让配置维度与模型保持一致并重建索引",
                        details={
                            "returned_dimension": len(vector),
                            "configured_dimension": self.dimension,
                        },
                    )
            if normalized:
                self.dimension = len(normalized[0])
            return normalized

        raise ValidationError(
            f"嵌入服务商在 {self.max_retries + 1} 次尝试后仍不可用 "
            f"（{last_error or '未知错误'}）；请检查配置的服务商，且不要记录其 URL 或密钥"
        )

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        batches = self._batches(texts)
        semaphore = asyncio.Semaphore(self.max_concurrency)

        async def run(batch: Sequence[str]) -> list[list[float]]:
            async with semaphore:
                return await self._embed_batch(client, batch)

        async with httpx.AsyncClient(
            timeout=self.timeout, transport=self._transport
        ) as client:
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
                "确定性哈希嵌入服务商在 dev/test 之外已禁用；"
                "请配置语义嵌入端点，或显式设置 "
                "APP_EMBEDDING_ALLOW_HASH_IN_PRODUCTION=true"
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
    raise ValidationError(f"不支持的嵌入服务商：{resolved.embedding_provider}")


__all__ = [
    "EmbeddingProvider",
    "HashEmbeddingProvider",
    "OpenAICompatibleEmbeddingProvider",
    "create_embedding_provider",
]
