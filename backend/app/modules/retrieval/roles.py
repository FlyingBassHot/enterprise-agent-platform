"""Bind persisted RAG roles to embedding/reranker providers for retrieval.

``RagRoleService(db).resolve("embedding"|"reranker")`` is the published entry.
This module turns a resolved role into a concrete provider, decrypting the
provider key only at call time. Neither the base URL nor the decrypted key is
ever written to Qdrant payloads, generation stats, or logs; only provider/model/
dimension/index-version identities are exposed.

An unbound/disabled embedding role falls back to the explicit environment
configuration (``APP_EMBEDDING_*``) so existing deployments keep working. An
unbound reranker falls back to the optional heuristic reranker when
``knowledge_rerank`` is enabled.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.contracts import RetrievalChunk
from app.core.exceptions import ModelError, ValidationError
from app.core.logging import get_logger
from app.core.security import decrypt_secret
from app.modules.knowledge.embeddings import (
    EmbeddingProvider,
    HashEmbeddingProvider,
    OpenAICompatibleEmbeddingProvider,
    create_embedding_provider,
)
from app.modules.knowledge.vector_store import HeuristicReranker, Reranker
from app.modules.model.models import ModelConfig, ModelProvider
from app.modules.model.rag_roles import ROLE_EMBEDDING, ROLE_RERANKER, RagRoleService
from app.modules.model.repository import ModelRepository
from app.modules.model.rerank import (
    build_rerank_payload,
    extract_rerank_results,
    normalize_rerank_style,
    rerank_url,
)

logger = get_logger(__name__)


@dataclass(slots=True)
class EmbeddingBinding:
    role_configured: bool
    provider_name: str
    provider_type: str
    model: str
    dimension: int
    index_version: str
    base_url: str | None = None
    api_key: str | None = None
    config_id: str | None = None
    batch_size: int | None = None
    max_input_tokens: int | None = None

    def identity(self) -> dict[str, Any]:
        """Safe-for-logs/payload identity; never contains URL or key."""

        return {
            "role_configured": self.role_configured,
            "provider": self.provider_name,
            "provider_type": self.provider_type,
            "model": self.model,
            "dimension": self.dimension,
            "index_version": self.index_version,
            "config_id": self.config_id,
        }

    def build(self, settings: Settings) -> EmbeddingProvider:
        if not self.role_configured:
            return create_embedding_provider(settings)
        if self.provider_type == "mock":
            return HashEmbeddingProvider(
                dimension=self.dimension,
                name=self.model or "mock-embedding",
                index_version=self.index_version,
            )
        if not self.base_url:
            raise ValidationError(
                "Embedding role provider has no base_url; fix the model provider config"
            )
        return OpenAICompatibleEmbeddingProvider(
            base_url=self.base_url,
            api_key=self.api_key,
            model=self.model,
            dimension=self.dimension,
            timeout=settings.embedding_timeout_seconds,
            index_version=self.index_version,
            batch_size=self.batch_size or settings.embedding_batch_size,
            max_input_chars=(
                self.max_input_tokens * 4
                if self.max_input_tokens
                else settings.embedding_max_input_chars
            ),
            max_retries=settings.embedding_max_retries,
            retry_backoff=settings.embedding_retry_backoff_seconds,
            max_concurrency=settings.embedding_max_concurrency,
            enforce_dimension=settings.embedding_enforce_dimension,
        )


async def _load_role_config(
    db: AsyncSession, config_id: str
) -> tuple[ModelConfig, ModelProvider | None, str]:
    repo = ModelRepository(db)
    config = await repo.get_config(config_id)
    if config is None:
        raise ValidationError("Bound embedding model config no longer exists")
    provider = await repo.get_provider(config.provider_id)
    api_key = ""
    if provider is not None and provider.api_key_encrypted:
        api_key = decrypt_secret(provider.api_key_encrypted)
    return config, provider, api_key


async def resolve_embedding_binding(
    db: AsyncSession, settings: Settings
) -> EmbeddingBinding:
    """Role binding when usable, otherwise the explicit env embedding config."""

    resolved = await RagRoleService(db).resolve(ROLE_EMBEDDING)
    if not resolved.available or not resolved.config_id:
        env = create_embedding_provider(settings)
        return EmbeddingBinding(
            role_configured=False,
            provider_name=env.name,
            provider_type="env",
            model=env.name,
            dimension=env.dimension,
            index_version=env.index_version,
            batch_size=settings.embedding_batch_size,
        )
    config, provider, api_key = await _load_role_config(db, resolved.config_id)
    dimension = int(resolved.embedding_dimensions or 0)
    if dimension <= 0:
        raise ValidationError(
            "Embedding role has no embedding_dimensions; set it on the role or "
            "model config extra before indexing"
        )
    return EmbeddingBinding(
        role_configured=True,
        provider_name=(provider.name if provider else "unknown"),
        provider_type=(provider.provider_type if provider else "unknown"),
        model=config.model_name,
        dimension=dimension,
        index_version=settings.embedding_index_version or "1",
        base_url=provider.base_url if provider else None,
        api_key=api_key,
        config_id=config.id,
        batch_size=resolved.batch_size,
        max_input_tokens=resolved.max_input_tokens,
    )


@dataclass(slots=True)
class RoleReranker:
    """Rerank adapter for OpenAI/Jina-compatible and DashScope native APIs."""

    base_url: str
    api_key: str
    model: str
    endpoint: str = ""
    timeout: float = 10.0
    transport: httpx.AsyncBaseTransport | None = None
    style: str = "openai"

    async def rerank(
        self,
        query: str,
        chunks: Sequence[RetrievalChunk],
        *,
        top_k: int,
    ) -> list[RetrievalChunk]:
        if not chunks:
            return []
        body = build_rerank_payload(
            style=self.style,
            model=self.model,
            query=query,
            documents=[chunk.content for chunk in chunks],
            top_n=max(1, int(top_k)),
        )
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        url = rerank_url(self.base_url, self.endpoint, self.style)
        try:
            async with httpx.AsyncClient(
                timeout=self.timeout, transport=self.transport
            ) as client:
                response = await client.post(url, headers=headers, json=body)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise ModelError(
                f"Reranker transport failed ({type(exc).__name__})"
            ) from exc
        if response.status_code >= 400:
            raise ModelError(f"Reranker returned HTTP {response.status_code}")
        payload = response.json()
        results = extract_rerank_results(self.style, payload)
        if results is None:
            raise ModelError("Reranker returned an unexpected payload")
        ranked: list[tuple[float, RetrievalChunk]] = []
        for item in results:
            if not isinstance(item, dict):
                continue
            index = item.get("index")
            score = item.get("relevance_score", item.get("score"))
            if not isinstance(index, int) or not 0 <= index < len(chunks):
                continue
            if not isinstance(score, (int, float)):
                continue
            ranked.append((float(score), chunks[index]))
        ranked.sort(key=lambda pair: (-pair[0], pair[1].chunk_id))
        return [
            chunk.model_copy(update={"score": round(score, 8)})
            for score, chunk in ranked[: max(1, int(top_k))]
        ]


async def resolve_reranker(
    db: AsyncSession, settings: Settings
) -> Reranker | None:
    resolved = await RagRoleService(db).resolve(ROLE_RERANKER)
    if not resolved.available or not resolved.config_id:
        if settings.knowledge_rerank:
            return HeuristicReranker(
                vector_weight=settings.knowledge_vector_weight,
                keyword_weight=settings.knowledge_keyword_weight,
            )
        return None
    config, provider, api_key = await _load_role_config(db, resolved.config_id)
    if provider is None:
        raise ValidationError("Reranker provider no longer exists")
    if provider.provider_type == "mock":
        return HeuristicReranker(
            vector_weight=settings.knowledge_vector_weight,
            keyword_weight=settings.knowledge_keyword_weight,
        )
    if not provider.base_url:
        raise ValidationError("Reranker provider has no base_url")
    extra = config.extra or {}
    return RoleReranker(
        base_url=provider.base_url,
        api_key=api_key,
        model=config.model_name,
        endpoint=str(extra.get("rerank_endpoint") or ""),
        timeout=settings.embedding_timeout_seconds,
        style=normalize_rerank_style(extra.get("rerank_style")),
    )


__all__ = [
    "EmbeddingBinding",
    "RoleReranker",
    "resolve_embedding_binding",
    "resolve_reranker",
]
