from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.core.logging import get_logger

logger = get_logger(__name__)

_RETRYABLE_STATUS = {408, 409, 425, 429, 500, 502, 503, 504}


class QdrantError(RuntimeError):
    """Base error for the vector index."""


class QdrantUnavailable(QdrantError):
    """Transport/connectivity failure: callers should degrade, not fail the run."""


class QdrantRequestError(QdrantError):
    """Qdrant accepted the connection but rejected the request."""

    def __init__(self, message: str, *, status_code: int = 0, body: str = "") -> None:
        super().__init__(message)
        self.status_code = status_code
        self.body = body


@dataclass(frozen=True)
class VectorPoint:
    id: str
    vector: Sequence[float]
    payload: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class VectorHit:
    id: str
    score: float
    payload: dict[str, Any] = field(default_factory=dict)


class QdrantHttpClient:
    """Minimal async Qdrant REST client.

    Only the stable REST surface needed by the platform is implemented, which
    keeps the backend dependency-free (``httpx`` is already required) while
    remaining wire-compatible with any Qdrant >= 1.10. Tests may inject an
    ``httpx.MockTransport``; production uses the configured ``qdrant_url``.
    """

    def __init__(
        self,
        *,
        url: str,
        api_key: str | None = None,
        timeout: float = 10.0,
        max_retries: int = 2,
        retry_backoff: float = 0.5,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.url = url.rstrip("/")
        self.api_key = api_key or ""
        self.timeout = max(1.0, float(timeout))
        self.max_retries = max(0, int(max_retries))
        self.retry_backoff = max(0.0, float(retry_backoff))
        self._transport = transport

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["api-key"] = self.api_key
        return headers

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.url,
            timeout=self.timeout,
            transport=self._transport,
        )

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        allow_not_found: bool = False,
    ) -> Any:
        last_error = ""
        async with self._client() as client:
            for attempt in range(self.max_retries + 1):
                try:
                    response = await client.request(
                        method,
                        path,
                        json=json,
                        params=params,
                        headers=self._headers(),
                    )
                except (httpx.TimeoutException, httpx.TransportError) as exc:
                    last_error = f"{type(exc).__name__}: {exc}"
                    if attempt < self.max_retries:
                        await asyncio.sleep(self.retry_backoff * (2**attempt))
                        continue
                    raise QdrantUnavailable(
                        f"Qdrant unreachable at {self.url}: {last_error}"
                    ) from exc

                if response.status_code == 404 and allow_not_found:
                    return None
                if response.status_code in _RETRYABLE_STATUS and attempt < self.max_retries:
                    last_error = f"HTTP {response.status_code}"
                    delay = self.retry_backoff * (2**attempt)
                    retry_after = response.headers.get("retry-after")
                    if retry_after:
                        try:
                            delay = max(delay, float(retry_after))
                        except ValueError:
                            pass
                    await asyncio.sleep(delay)
                    continue
                if response.status_code >= 400:
                    raise QdrantRequestError(
                        f"Qdrant {method} {path} failed ({response.status_code}): "
                        f"{response.text[:300]}",
                        status_code=response.status_code,
                        body=response.text[:1000],
                    )
                if not response.content:
                    return {}
                if "application/json" in response.headers.get("content-type", ""):
                    return response.json()
                return response.text

        raise QdrantUnavailable(
            f"Qdrant unreachable at {self.url}: {last_error or 'unknown error'}"
        )

    # ------------------------------------------------------------------ health

    async def health(self) -> dict[str, Any]:
        started = time.perf_counter()
        try:
            text = await self._request("GET", "/healthz")
            aliases = await self.list_aliases()
        except QdrantError as exc:
            return {
                "ok": False,
                "url": self.url,
                "latency_ms": round((time.perf_counter() - started) * 1000, 2),
                "error": f"{type(exc).__name__}: {exc}",
            }
        return {
            "ok": True,
            "url": self.url,
            "latency_ms": round((time.perf_counter() - started) * 1000, 2),
            "health": text,
            "aliases": aliases,
        }

    # -------------------------------------------------------------- collections

    async def collection_exists(self, name: str) -> bool:
        result = await self._request(
            "GET", f"/collections/{name}", allow_not_found=True
        )
        return result is not None

    async def create_collection(
        self, name: str, *, dimension: int, distance: str = "Cosine"
    ) -> bool:
        if dimension <= 0:
            raise QdrantRequestError("Qdrant collection dimension must be positive")
        if await self.collection_exists(name):
            return False
        await self._request(
            "PUT",
            f"/collections/{name}",
            json={"vectors": {"size": int(dimension), "distance": distance}},
        )
        return True

    async def delete_collection(self, name: str) -> None:
        await self._request(
            "DELETE", f"/collections/{name}", allow_not_found=True
        )

    async def create_payload_index(
        self, collection: str, field: str, schema: str
    ) -> None:
        await self._request(
            "PUT",
            f"/collections/{collection}/index",
            params={"wait": "true"},
            json={"field_name": field, "field_schema": schema},
        )

    async def count(self, collection: str) -> int:
        result = await self._request(
            "POST",
            f"/collections/{collection}/points/count",
            json={"exact": True},
        )
        return int((result or {}).get("result", {}).get("count", 0))

    # ------------------------------------------------------------------- points

    async def upsert(self, collection: str, points: Sequence[VectorPoint]) -> None:
        if not points:
            return
        await self._request(
            "PUT",
            f"/collections/{collection}/points",
            params={"wait": "true"},
            json={
                "points": [
                    {
                        "id": point.id,
                        "vector": list(point.vector),
                        "payload": point.payload,
                    }
                    for point in points
                ]
            },
        )

    async def search(
        self,
        collection: str,
        vector: Sequence[float],
        *,
        limit: int = 20,
        query_filter: dict[str, Any] | None = None,
        score_threshold: float | None = None,
    ) -> list[VectorHit]:
        if not vector:
            return []
        body: dict[str, Any] = {
            "vector": list(vector),
            "limit": max(1, int(limit)),
            "with_payload": True,
            "with_vector": False,
        }
        if query_filter:
            body["filter"] = query_filter
        if score_threshold is not None:
            body["score_threshold"] = float(score_threshold)
        result = await self._request(
            "POST", f"/collections/{collection}/points/search", json=body
        )
        hits = (result or {}).get("result", []) or []
        return [
            VectorHit(
                id=str(hit.get("id", "")),
                score=float(hit.get("score", 0.0)),
                payload=dict(hit.get("payload") or {}),
            )
            for hit in hits
        ]

    async def delete_points(
        self, collection: str, query_filter: dict[str, Any]
    ) -> None:
        await self._request(
            "POST",
            f"/collections/{collection}/points/delete",
            params={"wait": "true"},
            json={"filter": query_filter},
        )

    # ------------------------------------------------------------------- alias

    async def list_aliases(self) -> dict[str, str]:
        result = await self._request("GET", "/aliases")
        aliases = (result or {}).get("result", {}).get("aliases", []) or []
        return {
            str(item.get("alias_name")): str(item.get("collection_name"))
            for item in aliases
            if item.get("alias_name") and item.get("collection_name")
        }

    async def update_aliases(self, actions: Sequence[dict[str, Any]]) -> None:
        if not actions:
            return
        await self._request(
            "POST", "/collections/aliases", json={"actions": list(actions)}
        )

    async def switch_alias(self, *, alias: str, collection: str) -> None:
        existing = await self.list_aliases()
        actions: list[dict[str, Any]] = []
        current = existing.get(alias)
        if current and current != collection:
            actions.append({"delete_alias": {"alias_name": alias}})
        if current != collection:
            actions.append(
                {
                    "create_alias": {
                        "collection_name": collection,
                        "alias_name": alias,
                    }
                }
            )
        if actions:
            await self.update_aliases(actions)


def build_qdrant_client(
    settings: Any,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> Any | None:
    """Build the configured Qdrant client; ``None`` keeps keyword-only retrieval.

    ``APP_QDRANT_CLIENT=official`` (default) uses the official qdrant-client
    adapter; ``rest`` keeps the dependency-free httpx implementation for
    emergency fallback or transport-level tests.
    """

    url = (getattr(settings, "qdrant_url", "") or "").strip()
    if not url:
        return None
    mode = (getattr(settings, "qdrant_client_mode", "official") or "official").strip().lower()
    if mode in {"official", "auto"}:
        try:
            import qdrant_client  # noqa: F401
        except Exception:  # noqa: BLE001 - explicit fallback only
            if mode == "official":
                raise QdrantUnavailable(
                    "qdrant-client is required by APP_QDRANT_CLIENT=official"
                ) from None
        else:
            return QdrantOfficialClient(
                url=url,
                api_key=getattr(settings, "qdrant_api_key", None),
                timeout=getattr(settings, "qdrant_timeout_seconds", 10.0),
                max_retries=getattr(settings, "qdrant_max_retries", 2),
                retry_backoff=getattr(settings, "qdrant_retry_backoff_seconds", 0.5),
                prefer_grpc=bool(getattr(settings, "qdrant_prefer_grpc", False)),
            )
    return QdrantHttpClient(
        url=url,
        api_key=getattr(settings, "qdrant_api_key", None),
        timeout=getattr(settings, "qdrant_timeout_seconds", 10.0),
        max_retries=getattr(settings, "qdrant_max_retries", 2),
        retry_backoff=getattr(settings, "qdrant_retry_backoff_seconds", 0.5),
        transport=transport,
    )


__all__ = [
    "QdrantError",
    "QdrantHttpClient",
    "QdrantOfficialClient",
    "QdrantRequestError",
    "QdrantUnavailable",
    "VectorHit",
    "VectorPoint",
    "build_qdrant_client",
]


# ---------------------------------------------------------------------------
# Official qdrant-client adapter
# ---------------------------------------------------------------------------

def _to_condition(condition: dict[str, Any]) -> Any:
    from qdrant_client.http import models as qmodels

    if "must" in condition:
        return _to_filter(condition)
    if "should" in condition:
        return _to_filter(condition)
    if "must_not" in condition:
        return _to_filter(condition)
    key = str(condition.get("key") or "")
    match = condition.get("match") or {}
    if "any" in match:
        return qmodels.FieldCondition(
            key=key, match=qmodels.MatchAny(any=list(match["any"]))
        )
    return qmodels.FieldCondition(
        key=key, match=qmodels.MatchValue(value=match.get("value"))
    )


def _to_filter(spec: dict[str, Any] | None) -> Any:
    from qdrant_client.http import models as qmodels

    if not spec:
        return None
    return qmodels.Filter(
        must=[_to_condition(item) for item in spec.get("must", [])] or None,
        should=[_to_condition(item) for item in spec.get("should", [])] or None,
        must_not=[_to_condition(item) for item in spec.get("must_not", [])] or None,
    )


def _alias_actions(
    existing: dict[str, str], alias: str, collection: str
) -> list[dict[str, Any]]:
    actions: list[dict[str, Any]] = []
    current = existing.get(alias)
    if current and current != collection:
        actions.append({"delete_alias": {"alias_name": alias}})
    if current != collection:
        actions.append(
            {"create_alias": {"collection_name": collection, "alias_name": alias}}
        )
    return actions


class QdrantOfficialClient:
    """Adapter over the official ``qdrant-client`` async API.

    Implements the same small surface as :class:`QdrantHttpClient` so retrieval,
    indexing and generation code are independent of the transport. Each call
    opens and closes an ``AsyncQdrantClient``; the operation itself is a single
    round trip, and this keeps request-scoped services free of leaked sockets.
    """

    def __init__(
        self,
        *,
        url: str,
        api_key: str | None = None,
        timeout: float = 10.0,
        max_retries: int = 2,
        retry_backoff: float = 0.5,
        prefer_grpc: bool = False,
    ) -> None:
        self.url = url.rstrip("/")
        self.api_key = api_key or ""
        self.timeout = max(1.0, float(timeout))
        self.max_retries = max(0, int(max_retries))
        self.retry_backoff = max(0.0, float(retry_backoff))
        self.prefer_grpc = prefer_grpc

    def _kwargs(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "api_key": self.api_key or None,
            "timeout": int(self.timeout),
            "prefer_grpc": self.prefer_grpc,
            "check_compatibility": False,
        }

    @contextlib.asynccontextmanager
    async def _client(self):
        from qdrant_client import AsyncQdrantClient

        client = AsyncQdrantClient(**self._kwargs())
        try:
            yield client
        finally:
            await client.close()

    async def _call(self, operation: str, *args: Any, **kwargs: Any) -> Any:
        from qdrant_client.http.exceptions import UnexpectedResponse

        last_error = ""
        for attempt in range(self.max_retries + 1):
            try:
                async with self._client() as client:
                    return await getattr(client, operation)(*args, **kwargs)
            except (httpx.TransportError, httpx.TimeoutException) as exc:
                last_error = type(exc).__name__
            except UnexpectedResponse as exc:
                last_error = f"HTTP {exc.status_code}"
                if exc.status_code not in _RETRYABLE_STATUS:
                    raise QdrantRequestError(
                        f"Qdrant {operation} failed ({exc.status_code})",
                        status_code=int(exc.status_code),
                        body=str(exc.content)[:1000],
                    ) from exc
            except QdrantError:
                raise
            except Exception as exc:  # noqa: BLE001 - client raises its own types
                if "connection" not in type(exc).__name__.lower() and "timeout" not in (
                    type(exc).__name__.lower()
                ):
                    raise QdrantRequestError(
                        f"Qdrant {operation} failed ({type(exc).__name__})"
                    ) from exc
                last_error = type(exc).__name__
            if attempt < self.max_retries:
                await asyncio.sleep(self.retry_backoff * (2**attempt))
        raise QdrantUnavailable(
            f"Qdrant unreachable at {self.url}: {last_error or 'unknown error'}"
        )

    async def health(self) -> dict[str, Any]:
        started = time.perf_counter()
        try:
            collections = await self._call("get_collections")
            aliases = await self.list_aliases()
        except QdrantError as exc:
            return {
                "ok": False,
                "url": self.url,
                "client": "official",
                "latency_ms": round((time.perf_counter() - started) * 1000, 2),
                "error": f"{type(exc).__name__}",
            }
        return {
            "ok": True,
            "url": self.url,
            "client": "official",
            "latency_ms": round((time.perf_counter() - started) * 1000, 2),
            "collections": [item.name for item in collections.collections],
            "aliases": aliases,
        }

    async def collection_exists(self, name: str) -> bool:
        try:
            return bool(await self._call("collection_exists", name))
        except QdrantRequestError as exc:
            if exc.status_code == 404:
                return False
            raise

    async def create_collection(
        self, name: str, *, dimension: int, distance: str = "Cosine"
    ) -> bool:
        from qdrant_client.http import models as qmodels

        if dimension <= 0:
            raise QdrantRequestError("Qdrant collection dimension must be positive")
        if await self.collection_exists(name):
            return False
        await self._call(
            "create_collection",
            name,
            vectors_config=qmodels.VectorParams(
                size=int(dimension), distance=qmodels.Distance.COSINE
            ),
        )
        return True

    async def delete_collection(self, name: str) -> None:
        try:
            await self._call("delete_collection", name)
        except QdrantRequestError as exc:
            if exc.status_code != 404:
                raise

    async def create_payload_index(
        self, collection: str, field: str, schema: str
    ) -> None:
        from qdrant_client.http import models as qmodels

        mapping = {
            "keyword": qmodels.PayloadSchemaType.KEYWORD,
            "integer": qmodels.PayloadSchemaType.INTEGER,
            "bool": qmodels.PayloadSchemaType.BOOL,
            "float": qmodels.PayloadSchemaType.FLOAT,
            "text": qmodels.PayloadSchemaType.TEXT,
        }
        try:
            await self._call(
                "create_payload_index",
                collection,
                field_name=field,
                field_schema=mapping.get(schema, qmodels.PayloadSchemaType.KEYWORD),
                wait=True,
            )
        except QdrantRequestError as exc:
            # Qdrant may report "already exists" as a 4xx on some versions.
            if "already exists" not in str(exc.body).lower():
                raise

    async def count(self, collection: str) -> int:
        result = await self._call("count", collection, exact=True)
        return int(getattr(result, "count", result) or 0)

    async def upsert(self, collection: str, points: Sequence[VectorPoint]) -> None:
        from qdrant_client.http import models as qmodels

        if not points:
            return
        await self._call(
            "upsert",
            collection,
            points=[
                qmodels.PointStruct(
                    id=point.id,
                    vector=list(point.vector),
                    payload=dict(point.payload),
                )
                for point in points
            ],
            wait=True,
        )

    async def search(
        self,
        collection: str,
        vector: Sequence[float],
        *,
        limit: int = 20,
        query_filter: dict[str, Any] | None = None,
        score_threshold: float | None = None,
    ) -> list[VectorHit]:
        if not vector:
            return []
        response = await self._call(
            "query_points",
            collection,
            query=list(vector),
            limit=max(1, int(limit)),
            query_filter=_to_filter(query_filter),
            with_payload=True,
            with_vectors=False,
            score_threshold=score_threshold,
        )
        points = getattr(response, "points", response) or []
        return [
            VectorHit(
                id=str(point.id),
                score=float(point.score),
                payload=dict(point.payload or {}),
            )
            for point in points
        ]

    async def delete_points(
        self, collection: str, query_filter: dict[str, Any]
    ) -> None:
        from qdrant_client.http import models as qmodels

        await self._call(
            "delete",
            collection,
            points_selector=qmodels.FilterSelector(filter=_to_filter(query_filter)),
            wait=True,
        )

    async def list_aliases(self) -> dict[str, str]:
        response = await self._call("get_aliases")
        return {
            str(item.alias_name): str(item.collection_name)
            for item in getattr(response, "aliases", []) or []
        }

    async def update_aliases(self, actions: Sequence[dict[str, Any]]) -> None:
        from qdrant_client.http import models as qmodels

        if not actions:
            return
        operations: list[Any] = []
        for action in actions:
            if "delete_alias" in action:
                operations.append(
                    qmodels.DeleteAliasOperation(
                        delete_alias=qmodels.DeleteAlias(
                            alias_name=action["delete_alias"]["alias_name"]
                        )
                    )
                )
            if "create_alias" in action:
                item = action["create_alias"]
                operations.append(
                    qmodels.CreateAliasOperation(
                        create_alias=qmodels.CreateAlias(
                            collection_name=item["collection_name"],
                            alias_name=item["alias_name"],
                        )
                    )
                )
        await self._call("update_collection_aliases", operations)

    async def switch_alias(self, *, alias: str, collection: str) -> None:
        existing = await self.list_aliases()
        await self.update_aliases(_alias_actions(existing, alias, collection))
