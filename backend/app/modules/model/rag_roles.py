"""RAG model roles: Chat, Vision, Embedding, Memory and optional Reranker.

The platform already stores providers (encrypted API keys) and model configs;
this module maps the five RAG roles onto those rows instead of duplicating
credentials or endpoints.  Admins bind a role once; retrieval, parsing and
memory workers resolve it per request and never see secrets.

Behavior:

* ``chat`` falls back to the default enabled model config when unbound, so
  existing deployments keep working.
* ``memory`` inherits ``chat`` unless explicitly bound (``config_id`` NULL and
  enabled), matching the "Memory (may reuse Chat)" decision.
* ``embedding`` and ``vision`` must be bound explicitly: silently borrowing an
  unrelated chat model or a hash vector would hide misconfiguration.
* ``reranker`` is optional; unbound means disabled, not an error.

``probe`` performs a real connectivity check with synthetic input only: a tiny
chat completion for chat/vision/memory, ``POST {base_url}/embeddings`` with one
token for embeddings, and ``POST .../rerank`` (OpenAI/Jina or DashScope native,
chosen by the model config's ``extra.rerank_style``) for rerankers.  Mock
providers answer offline.  Responses carry model/dimension/latency metadata and
never the decrypted API key.
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

import httpx
from sqlalchemy import Boolean, DateTime, Integer, String, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.core.contracts import ChatMessage
from app.core.exceptions import ModelError, NotFoundError, ValidationError
from app.core.security import decrypt_secret
from app.infrastructure.database.base import Base, UUIDMixin
from app.modules.model.models import ModelConfig, ModelProvider
from app.modules.model.repository import ModelRepository
from app.modules.model.rerank import (
    build_rerank_payload,
    extract_rerank_results,
    normalize_rerank_style,
    rerank_url,
)
from app.modules.model.service import ModelService

ROLE_CHAT = "chat"
ROLE_VISION = "vision"
ROLE_EMBEDDING = "embedding"
ROLE_MEMORY = "memory"
ROLE_RERANKER = "reranker"
ROLES: tuple[str, ...] = (
    ROLE_CHAT,
    ROLE_VISION,
    ROLE_EMBEDDING,
    ROLE_MEMORY,
    ROLE_RERANKER,
)
OPTIONAL_ROLES = frozenset({ROLE_RERANKER})
RoleName = Literal["chat", "vision", "embedding", "memory", "reranker"]

ROLE_LABELS = {
    ROLE_CHAT: "Chat",
    ROLE_VISION: "Vision",
    ROLE_EMBEDDING: "Embedding",
    ROLE_MEMORY: "Memory（可继承 Chat）",
    ROLE_RERANKER: "Reranker（可选）",
}

DEFAULT_EMBEDDING_DIM = 1024


class RagModelRole(UUIDMixin, Base):
    """One admin binding per RAG role; NULL ``config_id`` means inherit/off."""

    __tablename__ = "rag_model_roles"

    role: Mapped[str] = mapped_column(
        String(16), unique=True, index=True, nullable=False
    )
    config_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="1", nullable=False
    )
    embedding_dimensions: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    batch_size: Mapped[int | None] = mapped_column(Integer, nullable=True)
    updated_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


@dataclass(slots=True)
class ResolvedRole:
    role: str
    label: str
    enabled: bool
    optional: bool
    direct_config_id: str | None = None
    config_id: str | None = None
    inherited_from: str | None = None
    config_name: str = ""
    provider_name: str = ""
    provider_type: str = ""
    model_name: str = ""
    base_url: str | None = None
    supports_vision: bool = False
    embedding_dimensions: int | None = None
    max_input_tokens: int | None = None
    batch_size: int | None = None
    issues: list[str] = field(default_factory=list)

    @property
    def available(self) -> bool:
        return self.enabled and bool(self.config_id) and not self.issues

    def as_dict(self) -> dict[str, Any]:
        return {
            "role": self.role,
            "label": self.label,
            "enabled": self.enabled,
            "optional": self.optional,
            "available": self.available,
            "direct_config_id": self.direct_config_id,
            "config_id": self.config_id,
            "inherited_from": self.inherited_from,
            "config_name": self.config_name,
            "provider_name": self.provider_name,
            "provider_type": self.provider_type,
            "model_name": self.model_name,
            "supports_vision": self.supports_vision,
            "embedding_dimensions": self.embedding_dimensions,
            "max_input_tokens": self.max_input_tokens,
            "batch_size": self.batch_size,
            "issues": list(self.issues),
        }


class RagRoleUnavailable(ModelError):
    """Raised when a worker requires a role that is not usable."""

    def __init__(self, role: str, issues: Sequence[str]) -> None:
        detail = "; ".join(issues) or "not configured"
        super().__init__(f"RAG model role {role!r} is unavailable: {detail}")
        self.role = role
        self.issues = list(issues)


def _now() -> datetime:
    return datetime.now(UTC)


class RagRoleService:
    def __init__(
        self,
        db: AsyncSession,
        *,
        http_transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.db = db
        self.repo = ModelRepository(db)
        self.http_transport = http_transport

    # ------------------------------------------------------------------ storage

    async def _row(self, role: str) -> RagModelRole | None:
        return await self.db.scalar(
            select(RagModelRole).where(RagModelRole.role == role)
        )

    async def _upsert(
        self,
        role: str,
        *,
        config_id: str | None,
        enabled: bool,
        embedding_dimensions: int | None,
        max_input_tokens: int | None,
        batch_size: int | None,
        actor_id: str | None,
    ) -> RagModelRole:
        row = await self._row(role)
        if row is None:
            row = RagModelRole(role=role)
            self.db.add(row)
        row.config_id = config_id
        row.enabled = enabled
        row.embedding_dimensions = embedding_dimensions
        row.max_input_tokens = max_input_tokens
        row.batch_size = batch_size
        row.updated_by = actor_id
        row.updated_at = _now()
        await self.db.commit()
        await self.db.refresh(row)
        return row

    async def reset(self, role: str) -> None:
        self._validate_role(role)
        row = await self._row(role)
        if row is not None:
            await self.db.delete(row)
            await self.db.commit()

    @staticmethod
    def _validate_role(role: str) -> str:
        if role not in ROLES:
            raise ValidationError(f"Unknown RAG role: {role}")
        return role

    async def set_role(
        self,
        role: str,
        *,
        config_id: str | None,
        enabled: bool = True,
        embedding_dimensions: int | None = None,
        max_input_tokens: int | None = None,
        batch_size: int | None = None,
        actor_id: str | None = None,
    ) -> ResolvedRole:
        self._validate_role(role)
        config: ModelConfig | None = None
        provider: ModelProvider | None = None
        if config_id:
            config = await self.repo.get_config(config_id)
            if config is None:
                raise NotFoundError(f"Model config {config_id} not found")
            provider = await self.repo.get_provider(config.provider_id)
            if provider is None:
                raise NotFoundError("Model provider not found")
            if not config.enabled or not provider.enabled:
                raise ValidationError(
                    f"Model config {config.name} or its provider is disabled"
                )

        if role in {ROLE_CHAT, ROLE_EMBEDDING, ROLE_VISION} and not config_id:
            if role == ROLE_CHAT:
                # Explicit NULL for chat is the documented "use default" reset.
                pass
            elif role == ROLE_VISION:
                raise ValidationError("vision requires an explicit vision-capable model config")
            else:
                raise ValidationError("embedding requires an explicit model config")

        capabilities = (config.capabilities or {}) if config else {}
        if role == ROLE_VISION and config is not None:
            if not bool(capabilities.get("supports_vision", False)):
                raise ValidationError(
                    f"Model config {config.name} does not declare supports_vision"
                )

        if role == ROLE_EMBEDDING and config is not None:
            extra = config.extra or {}
            dimensions = (
                embedding_dimensions
                or int(extra.get("embedding_dimensions") or 0)
                or int(capabilities.get("embedding_dimensions") or 0)
            )
            if dimensions <= 0:
                raise ValidationError(
                    "embedding_dimensions is required (role field or config.extra)"
                )
            embedding_dimensions = dimensions

        if embedding_dimensions is not None and embedding_dimensions <= 0:
            raise ValidationError("embedding_dimensions must be positive")
        if max_input_tokens is not None and max_input_tokens <= 0:
            raise ValidationError("max_input_tokens must be positive")
        if batch_size is not None and batch_size <= 0:
            raise ValidationError("batch_size must be positive")

        await self._upsert(
            role,
            config_id=config_id,
            enabled=enabled,
            embedding_dimensions=embedding_dimensions,
            max_input_tokens=max_input_tokens,
            batch_size=batch_size,
            actor_id=actor_id,
        )
        return await self.resolve(role)

    # --------------------------------------------------------------- resolution

    async def _load_config(
        self, config: ModelConfig
    ) -> tuple[ModelConfig, ModelProvider | None]:
        provider = await self.repo.get_provider(config.provider_id)
        return config, provider

    async def _chat_config(self) -> tuple[ModelConfig | None, str | None, list[str]]:
        row = await self._row(ROLE_CHAT)
        issues: list[str] = []
        if row is not None and not row.enabled:
            return None, None, ["chat role is disabled"]
        if row is not None and row.config_id:
            config = await self.repo.get_config(row.config_id)
            if config is None:
                return None, None, ["bound chat model config no longer exists"]
            return config, None, issues
        config = await self.repo.get_default_config() or await self.repo.get_first_enabled()
        if config is None:
            return None, "builtin", ["no chat model config is configured (builtin mock)"]
        return config, "default", issues

    async def resolve(self, role: str) -> ResolvedRole:
        self._validate_role(role)
        resolved = ResolvedRole(
            role=role,
            label=ROLE_LABELS.get(role, role),
            enabled=True,
            optional=role in OPTIONAL_ROLES,
        )
        row = await self._row(role)
        if row is not None:
            resolved.direct_config_id = row.config_id
            resolved.embedding_dimensions = row.embedding_dimensions
            resolved.max_input_tokens = row.max_input_tokens
            resolved.batch_size = row.batch_size
            if not row.enabled:
                resolved.enabled = False
                resolved.issues.append("role is disabled")
                return resolved

        if role == ROLE_MEMORY:
            if row is not None and row.config_id:
                config = await self.repo.get_config(row.config_id)
                if config is None:
                    resolved.issues.append("bound memory model config no longer exists")
                    return resolved
                return await self._fill(resolved, config, inherited_from=None)
            chat = await self.resolve(ROLE_CHAT)
            resolved.config_id = chat.config_id
            resolved.inherited_from = ROLE_CHAT
            if chat.config_id is None:
                resolved.issues.append(chat.issues[0] if chat.issues else "chat is unavailable")
                return resolved
            return await self._fill(resolved, await self.repo.get_config(chat.config_id), inherited_from=ROLE_CHAT)

        if role == ROLE_CHAT:
            config, inherited, issues = await self._chat_config()
            resolved.inherited_from = inherited
            if config is None:
                resolved.issues.extend(issues)
                resolved.enabled = False if row is not None and not row.enabled else True
                return resolved
            return await self._fill(resolved, config, inherited_from=inherited)

        # vision / embedding / reranker need an explicit binding
        if row is None or not row.config_id:
            if role in OPTIONAL_ROLES:
                resolved.issues.append("optional role is not configured")
            else:
                resolved.issues.append(f"{role} role is not configured")
            return resolved
        config = await self.repo.get_config(row.config_id)
        if config is None:
            resolved.issues.append("bound model config no longer exists")
            return resolved
        resolved = await self._fill(resolved, config, inherited_from=None)
        if role == ROLE_VISION and not resolved.supports_vision:
            resolved.issues.append("model config does not declare supports_vision")
        if role == ROLE_EMBEDDING:
            if not resolved.embedding_dimensions:
                resolved.issues.append("embedding_dimensions is not configured")
        return resolved

    async def _fill(
        self,
        resolved: ResolvedRole,
        config: ModelConfig | None,
        *,
        inherited_from: str | None,
    ) -> ResolvedRole:
        if config is None:
            resolved.issues.append("bound model config no longer exists")
            return resolved
        provider = await self.repo.get_provider(config.provider_id)
        resolved.config_id = config.id
        resolved.config_name = config.name
        resolved.model_name = config.model_name
        resolved.base_url = provider.base_url if provider else None
        resolved.provider_name = provider.name if provider else "unknown"
        resolved.provider_type = provider.provider_type if provider else "unknown"
        capabilities = config.capabilities or {}
        resolved.supports_vision = bool(capabilities.get("supports_vision", False))
        if resolved.embedding_dimensions is None:
            extra = config.extra or {}
            resolved.embedding_dimensions = (
                int(extra.get("embedding_dimensions") or 0) or None
            )
        if provider is None:
            resolved.issues.append("bound model provider no longer exists")
        elif not provider.enabled:
            resolved.issues.append("model provider is disabled")
        if not config.enabled:
            resolved.issues.append("model config is disabled")
        resolved.inherited_from = inherited_from
        return resolved

    async def list_roles(self) -> list[ResolvedRole]:
        return [await self.resolve(role) for role in ROLES]

    # ------------------------------------------------------------- connectivity

    async def _provider_and_key(
        self, config: ModelConfig
    ) -> tuple[ModelProvider, str]:
        provider = await self.repo.get_provider(config.provider_id)
        if provider is None:
            raise NotFoundError("Model provider not found")
        return provider, decrypt_secret(provider.api_key_encrypted)

    async def _chat_ping(self, config_id: str) -> tuple[bool, str]:
        started = time.perf_counter()
        try:
            await ModelService(self.db).chat(
                model_config_id=config_id,
                messages=[ChatMessage(role="user", content="ping")],
                max_tokens=8,
                temperature=0.0,
            )
        except (ModelError, NotFoundError) as error:
            return False, str(error)[:300]
        return True, f"chat completion ok in {round((time.perf_counter() - started) * 1000)}ms"

    def _client(self, timeout: float) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=timeout, transport=self.http_transport)

    async def _embedding_probe(
        self, resolved: ResolvedRole, *, timeout: float
    ) -> dict[str, Any]:
        assert resolved.config_id is not None
        config = await self.repo.get_config(resolved.config_id)
        if config is None:
            return {"ok": False, "message": "model config no longer exists"}
        provider, api_key = await self._provider_and_key(config)
        configured = resolved.embedding_dimensions
        if provider.provider_type == "mock":
            dimension = configured or DEFAULT_EMBEDDING_DIM
            return {
                "ok": configured is None or dimension == configured,
                "message": "mock provider answered offline",
                "dimension": dimension,
            }
        if not provider.base_url:
            return {"ok": False, "message": "provider base_url is empty"}
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        started = time.perf_counter()
        try:
            async with self._client(timeout) as client:
                response = await client.post(
                    f"{provider.base_url.rstrip('/')}/embeddings",
                    headers=headers,
                    json={"model": config.model_name, "input": ["ping"]},
                )
        except httpx.HTTPError as error:
            return {"ok": False, "message": f"transport error: {type(error).__name__}"}
        latency = round((time.perf_counter() - started) * 1000)
        if response.status_code >= 400:
            return {
                "ok": False,
                "message": f"HTTP {response.status_code}: {response.text[:200]}",
                "latency_ms": latency,
            }
        try:
            payload = response.json()
            vector = payload["data"][0]["embedding"]
            dimension = len(vector) if isinstance(vector, list) else 0
        except (ValueError, KeyError, IndexError, TypeError):
            return {
                "ok": False,
                "message": "response is not an OpenAI-compatible embeddings payload",
                "latency_ms": latency,
            }
        if not dimension:
            return {"ok": False, "message": "empty embedding vector", "latency_ms": latency}
        if configured and dimension != configured:
            return {
                "ok": False,
                "message": f"dimension mismatch: configured {configured}, provider {dimension}",
                "dimension": dimension,
                "latency_ms": latency,
            }
        return {
            "ok": True,
            "message": f"embeddings ok in {latency}ms",
            "dimension": dimension,
            "latency_ms": latency,
        }

    async def _rerank_probe(
        self, resolved: ResolvedRole, *, timeout: float
    ) -> dict[str, Any]:
        assert resolved.config_id is not None
        config = await self.repo.get_config(resolved.config_id)
        if config is None:
            return {"ok": False, "message": "model config no longer exists"}
        provider, api_key = await self._provider_and_key(config)
        if provider.provider_type == "mock":
            return {"ok": True, "message": "mock provider answered offline"}
        if not provider.base_url:
            return {"ok": False, "message": "provider base_url is empty"}
        extra = config.extra or {}
        style = normalize_rerank_style(extra.get("rerank_style"))
        url = rerank_url(
            provider.base_url, str(extra.get("rerank_endpoint") or ""), style
        )
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        started = time.perf_counter()
        try:
            async with self._client(timeout) as client:
                response = await client.post(
                    url,
                    headers=headers,
                    json=build_rerank_payload(
                        style=style,
                        model=config.model_name,
                        query="ping",
                        documents=["alpha", "beta"],
                        top_n=1,
                    ),
                )
        except httpx.HTTPError as error:
            return {"ok": False, "message": f"transport error: {type(error).__name__}"}
        latency = round((time.perf_counter() - started) * 1000)
        if response.status_code in {404, 405}:
            return {
                "ok": False,
                "message": "provider does not expose a /rerank endpoint",
                "latency_ms": latency,
            }
        if response.status_code >= 400:
            return {
                "ok": False,
                "message": f"HTTP {response.status_code}: {response.text[:200]}",
                "latency_ms": latency,
            }
        try:
            results = extract_rerank_results(style, response.json())
            ok = bool(results)
        except ValueError:
            ok = False
        return {
            "ok": ok,
            "message": f"rerank ok in {latency}ms" if ok else "unexpected rerank payload",
            "latency_ms": latency,
        }

    async def probe(self, role: str, *, timeout: float = 10.0) -> dict[str, Any]:
        self._validate_role(role)
        resolved = await self.resolve(role)
        base = {
            "role": role,
            "config_id": resolved.config_id,
            "config_name": resolved.config_name,
            "provider_type": resolved.provider_type,
            "model_name": resolved.model_name,
            "inherited_from": resolved.inherited_from,
            "optional": resolved.optional,
        }
        if not resolved.available:
            return {
                **base,
                "ok": False,
                "message": "role is not available: " + ("; ".join(resolved.issues) or "unconfigured"),
            }
        started = time.perf_counter()
        try:
            if role == ROLE_EMBEDDING:
                outcome = await self._embedding_probe(resolved, timeout=timeout)
            elif role == ROLE_RERANKER:
                outcome = await self._rerank_probe(resolved, timeout=timeout)
            else:
                assert resolved.config_id is not None
                ok, message = await self._chat_ping(resolved.config_id)
                outcome = {"ok": ok, "message": message}
        except (ModelError, NotFoundError) as error:
            outcome = {"ok": False, "message": str(error)[:300]}
        outcome.setdefault("latency_ms", round((time.perf_counter() - started) * 1000))
        return {**base, **outcome}

    async def probe_all(self, *, timeout: float = 10.0) -> list[dict[str, Any]]:
        return [await self.probe(role, timeout=timeout) for role in ROLES]


# ---------------------------------------------------------------- public helpers


async def resolve_rag_role(
    db: AsyncSession, role: str, *, transport: httpx.AsyncBaseTransport | None = None
) -> ResolvedRole:
    """Entry point for retrieval/parsing/memory workers (no secrets)."""

    return await RagRoleService(db, http_transport=transport).resolve(role)


async def require_rag_role(
    db: AsyncSession, role: str, *, transport: httpx.AsyncBaseTransport | None = None
) -> ResolvedRole:
    resolved = await resolve_rag_role(db, role, transport=transport)
    if not resolved.available:
        raise RagRoleUnavailable(role, resolved.issues)
    return resolved


async def embedding_role(db: AsyncSession) -> ResolvedRole:
    """Embedding binding for index/query workers; never silently falls back."""

    return await require_rag_role(db, ROLE_EMBEDDING)


async def memory_role(db: AsyncSession) -> ResolvedRole:
    return await require_rag_role(db, ROLE_MEMORY)


async def chat_role(db: AsyncSession) -> ResolvedRole:
    return await resolve_rag_role(db, ROLE_CHAT)


__all__ = [
    "DEFAULT_EMBEDDING_DIM",
    "ROLE_CHAT",
    "ROLE_EMBEDDING",
    "ROLE_LABELS",
    "ROLE_MEMORY",
    "ROLE_RERANKER",
    "ROLE_VISION",
    "ROLES",
    "OPTIONAL_ROLES",
    "RagModelRole",
    "RagRoleService",
    "RagRoleUnavailable",
    "ResolvedRole",
    "chat_role",
    "embedding_role",
    "memory_role",
    "require_rag_role",
    "resolve_rag_role",
]
