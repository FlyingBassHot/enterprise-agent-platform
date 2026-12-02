"""Concurrency-safe ToolGateway.

The runtime may execute several tool calls from one model turn in parallel.
``ToolService`` is bound to a single ``AsyncSession``, which is not safe for
concurrent use, so this adapter gives every call its own short-lived session.

The default file-backed SQLite engine supports this (WAL + busy timeout). The
``:memory:`` URL uses ``StaticPool`` and therefore one shared connection; do not
enable parallel tool calls with an in-memory database.
"""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.contracts import (
    ToolDescriptor,
    ToolExecutionResult,
    ToolInvocation,
    UserContext,
)


class SessionToolGateway:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self.session_factory: async_sessionmaker[AsyncSession] = session_factory

    async def describe(
        self, names: Sequence[str], user: UserContext
    ) -> list[ToolDescriptor]:
        from app.modules.tool.service import ToolService

        async with self.session_factory() as db:
            return await ToolService(db).describe(names, user)

    async def execute(
        self, invocation: ToolInvocation, user: UserContext
    ) -> ToolExecutionResult:
        from app.modules.tool.service import ToolService

        async with self.session_factory() as db:
            return await ToolService(db).execute(invocation, user)


__all__ = ["SessionToolGateway"]
