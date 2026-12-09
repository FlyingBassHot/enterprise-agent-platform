"""Memory model-role resolution (§7 RAG roles).

Production extraction, relation planning and consolidation run on the bound
``memory`` role (which inherits ``chat`` when unbound). Workers resolve the
config id here; the gateway itself is the existing ``ModelService`` so no
second credential path exists.
"""

from __future__ import annotations

import logging

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.contracts import ModelGateway
from app.infrastructure.database.session import get_session_factory

logger = logging.getLogger(__name__)


async def resolve_memory_config_id(
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> str | None:
    """Return the memory role's effective config id, or ``None`` if unusable."""

    from app.modules.model.rag_roles import ROLE_MEMORY, resolve_rag_role

    factory = session_factory or get_session_factory()
    try:
        async with factory() as db:
            resolved = await resolve_rag_role(db, ROLE_MEMORY)
    except Exception:  # noqa: BLE001 - role tables may not exist in tests
        logger.warning("memory model role lookup failed", exc_info=True)
        return None
    return resolved.config_id if resolved.available else None


async def require_memory_gateway(
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> tuple[ModelGateway, str | None] | None:
    """Resolve gateway + config for consolidation; ``None`` means defer."""

    from app.modules.model.rag_roles import RagRoleUnavailable, memory_role
    from app.modules.model.service import ModelService

    factory = session_factory or get_session_factory()
    async with factory() as db:
        try:
            resolved = await memory_role(db)
        except RagRoleUnavailable:
            logger.info("memory model role unavailable; consolidation deferred")
            return None
        return ModelService(db), resolved.config_id


__all__ = ["require_memory_gateway", "resolve_memory_config_id"]
