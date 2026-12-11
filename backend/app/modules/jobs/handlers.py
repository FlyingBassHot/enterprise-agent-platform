"""Handler contract for durable jobs.

Handlers are async callables registered per job type.  The worker claims a
row, starts a heartbeat, then calls the handler with a :class:`JobContext`.
Handlers must:

* open their own short-lived database sessions (``ctx.session_factory``); the
  claiming transaction is already committed before the handler runs, and no
  external/model call may happen inside a database transaction;
* be idempotent for the same ``resource_id`` + payload version, because a
  lease may expire after side effects but before the success commit;
* cooperate with cancellation by calling ``ctx.raise_if_stopped()`` at safe
  checkpoints (the worker also cancels the handler task when the lease is
  lost or the job is cancelled);
* return a JSON-serialisable ``dict`` (stored as ``job.result``) or ``None``.

Raise :class:`JobError` for an expected failure with a stable code and an
explicit retry decision.  Any other exception is retried until
``max_attempts`` is exhausted.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.modules.jobs.constants import validate_job_type
from app.modules.jobs.models import Job


class JobError(Exception):
    """Expected handler failure carrying a stable error code."""

    def __init__(self, code: str, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable


class JobHandlerConfigurationError(RuntimeError):
    """Duplicate or missing handler registration; fail startup loudly."""


class JobCancelled(Exception):
    """Raised by ``ctx.raise_if_stopped``; the job row is already terminal."""


@dataclass(slots=True)
class JobContext:
    job_id: str
    user_id: str
    job_type: str
    resource_id: str | None
    payload: dict[str, Any]
    attempt: int
    max_attempts: int
    worker_id: str
    lease_token: str
    session_factory: async_sessionmaker[AsyncSession]
    settings: Any = None
    _abandoned: bool = field(default=False, init=False, repr=False)
    _cancelled: bool = field(default=False, init=False, repr=False)

    @property
    def cancelled(self) -> bool:
        """True once a heartbeat observed cancellation or a lost lease."""

        return self._cancelled or self._abandoned

    def mark_abandoned(self) -> None:
        self._abandoned = True

    def mark_cancelled(self) -> None:
        self._cancelled = True

    async def check_cancelled(self) -> bool:
        """Read the row; cancellation requires both status and lease token.

        A token mismatch means the lease expired and another worker may own
        the job, so this handler must stop even if the status still reads
        ``running`` in a stale transaction.
        """

        async with self.session_factory() as db:
            owned = await db.scalar(
                select(Job.id).where(
                    Job.id == self.job_id,
                    Job.status == "running",
                    Job.lease_token == self.lease_token,
                )
            )
        if owned is None:
            self._cancelled = True
        return self.cancelled

    def raise_if_stopped(self) -> None:
        if self.cancelled:
            raise JobCancelled(f"job {self.job_id} is no longer running")


JobHandler = Callable[[JobContext], Awaitable[Mapping[str, Any] | None]]

_HANDLERS: dict[str, JobHandler] = {}


def register_job_handler(
    job_type: str, handler: JobHandler | None = None
) -> JobHandler | Callable[[JobHandler], JobHandler]:
    """Register a handler, directly or as a decorator.

    ``@register_job_handler("document_parse")`` and
    ``register_job_handler("document_parse", fn)`` are both supported.
    Re-registering a type replaces the previous handler (integration hook).
    """

    validate_job_type(job_type)

    def _register(fn: JobHandler) -> JobHandler:
        existing = _HANDLERS.get(job_type)
        if existing is not None and existing is not fn:
            raise JobHandlerConfigurationError(
                f"handler for {job_type!r} is already registered; refusing to overwrite it"
            )
        _HANDLERS[job_type] = fn
        return fn

    if handler is not None:
        return _register(handler)
    return _register


def get_job_handler(job_type: str) -> JobHandler | None:
    return _HANDLERS.get(job_type)


def registered_job_types() -> frozenset[str]:
    return frozenset(_HANDLERS)


def clear_job_handlers() -> None:
    """Test/integration helper; production code should not clear the registry."""

    _HANDLERS.clear()


__all__ = [
    "JobCancelled",
    "JobContext",
    "JobError",
    "JobHandler",
    "JobHandlerConfigurationError",
    "clear_job_handlers",
    "get_job_handler",
    "register_job_handler",
    "registered_job_types",
]
