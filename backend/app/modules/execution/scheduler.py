"""Single-process execution scheduler with bounded, fair queues.

The scheduler owns no database state.  Callers pass a ``runner`` coroutine and
optional callbacks that persist status transitions; the scheduler only tracks
slots, queue order and running tasks.  It is intentionally dependency free so
it can be tested without the runtime.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from app.core.config import get_settings
from app.core.logging import get_logger

logger = get_logger(__name__)

Runner = Callable[[], Awaitable[None]]
Callback = Callable[[], Awaitable[None]]


@dataclass(slots=True)
class SchedulerStats:
    agent_id: str
    running: int
    queued: int
    max_concurrency: int
    max_queue_size: int
    updated_at: datetime


@dataclass(slots=True)
class _Queued:
    execution_id: str
    agent_id: str
    user_id: str
    runner: Runner
    max_concurrency: int
    max_queue_size: int
    on_queued: Callback | None
    on_started: Callback | None


@dataclass(slots=True)
class _Active:
    execution_id: str
    agent_id: str
    user_id: str
    max_concurrency: int
    on_started: Callback | None
    task: asyncio.Task[None] | None = None
    released: bool = False


class ExecutionScheduler:
    """Bounded concurrency across agents, users and the whole process."""

    def __init__(self, *, global_limit: int = 8, per_user_limit: int = 2) -> None:
        if global_limit < 1:
            raise ValueError("global_limit must be >= 1")
        if per_user_limit < 1:
            raise ValueError("per_user_limit must be >= 1")
        self.global_limit = global_limit
        self.per_user_limit = per_user_limit

        self._running: dict[str, _Active] = {}
        self._queue: OrderedDict[str, _Queued] = OrderedDict()
        self._agent_running: dict[str, int] = {}
        self._agent_queued: dict[str, int] = {}
        self._user_running: dict[str, int] = {}
        self._agent_limits: dict[str, tuple[int, int]] = {}
        self._updated_at: dict[str, datetime] = {}
        self._callback_tasks: set[asyncio.Task[None]] = set()

    # ------------------------------------------------------------------ public

    def admit(
        self,
        *,
        agent_id: str,
        user_id: str,
        max_concurrency: int,
        max_queue_size: int,
    ) -> bool:
        """Return True when a submission would be accepted right now.

        Side-effect free: it only records the agent's configured limits so a
        later ``snapshot`` can report them even while the queue is empty.
        """

        concurrency = max(1, int(max_concurrency))
        queue_size = max(0, int(max_queue_size))
        self._agent_limits[agent_id] = (concurrency, queue_size)
        if self._can_start(agent_id, user_id, concurrency):
            return True
        return self._agent_queued.get(agent_id, 0) < queue_size

    async def submit(
        self,
        execution_id: str,
        *,
        agent_id: str,
        user_id: str,
        runner: Runner,
        max_concurrency: int = 4,
        max_queue_size: int = 20,
        on_queued: Callback | None = None,
        on_started: Callback | None = None,
    ) -> bool:
        """Queue or start a runner without waiting for it.

        Returns False when the agent queue is full or the execution id is
        already tracked.  Never blocks on the runner or on callbacks.
        """

        if execution_id in self._running or execution_id in self._queue:
            return False
        concurrency = max(1, int(max_concurrency))
        queue_size = max(0, int(max_queue_size))
        self._agent_limits[agent_id] = (concurrency, queue_size)

        # Settle any runnable queued work first so the admission decision sees
        # current counters.
        self._dispatch()

        will_start = self._can_start(agent_id, user_id, concurrency)
        if not will_start and self._agent_queued.get(agent_id, 0) >= queue_size:
            return False

        item = _Queued(
            execution_id=execution_id,
            agent_id=agent_id,
            user_id=user_id,
            runner=runner,
            max_concurrency=concurrency,
            max_queue_size=queue_size,
            on_queued=on_queued,
            on_started=on_started,
        )
        self._queue[execution_id] = item
        self._agent_queued[agent_id] = self._agent_queued.get(agent_id, 0) + 1
        self._touch(agent_id)
        self._dispatch()

        # Only report "queued" when the item is actually still waiting; a task
        # that started immediately gets on_started from the worker instead.
        if execution_id in self._queue and on_queued is not None:
            self._spawn_callback(on_queued)
        return True

    async def cancel(self, execution_id: str) -> bool:
        """Remove a queued task or cancel a running one and free its slots."""

        queued = self._queue.pop(execution_id, None)
        if queued is not None:
            self._dec_agent_queued(queued.agent_id)
            self._touch(queued.agent_id)
            return True

        active = self._running.get(execution_id)
        if active is None:
            return False
        self._release(active)
        if (
            active.task is not None
            and not active.task.done()
            and not active.task.cancelling()
        ):
            active.task.cancel()
        self._dispatch()
        return True

    def queue_position(self, execution_id: str) -> int | None:
        """1-based position within the execution's agent queue, else None."""

        item = self._queue.get(execution_id)
        if item is None:
            return None
        position = 0
        for queued in self._queue.values():
            if queued.agent_id != item.agent_id:
                continue
            position += 1
            if queued.execution_id == execution_id:
                return position
        return None

    def snapshot(self, agent_id: str) -> SchedulerStats:
        settings = get_settings()
        default_concurrency = settings.execution_agent_default_max_concurrency
        default_queue_size = settings.execution_agent_default_queue_size
        configured = self._agent_limits.get(agent_id)
        max_concurrency, max_queue_size = configured or (
            default_concurrency,
            default_queue_size,
        )
        return SchedulerStats(
            agent_id=agent_id,
            running=self._agent_running.get(agent_id, 0),
            queued=self._agent_queued.get(agent_id, 0),
            max_concurrency=max_concurrency,
            max_queue_size=max_queue_size,
            updated_at=self._updated_at.get(agent_id) or datetime.now(UTC),
        )

    def stats(self) -> dict[str, SchedulerStats]:
        agent_ids = (
            set(self._agent_running)
            | set(self._agent_queued)
            | set(self._agent_limits)
            | set(self._updated_at)
        )
        return {agent_id: self.snapshot(agent_id) for agent_id in sorted(agent_ids)}

    def active_ids(self) -> set[str]:
        """Execution ids currently occupying a running slot."""

        return set(self._running)

    def queued_ids(self) -> set[str]:
        """Execution ids currently waiting in a queue."""

        return set(self._queue)

    async def cancel_all(self) -> None:
        """Cancel every queued and running runner, releasing all slots."""

        for execution_id in list(self._queue):
            await self.cancel(execution_id)
        active_tasks = [
            active.task
            for active in list(self._running.values())
            if active.task is not None and not active.task.done()
        ]
        for execution_id in list(self._running):
            await self.cancel(execution_id)
        if active_tasks:
            await asyncio.gather(*active_tasks, return_exceptions=True)
        if self._callback_tasks:
            pending = [task for task in self._callback_tasks if not task.done()]
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)

    async def drain(self) -> None:
        """Wait for every queued and running runner to finish."""

        while True:
            self._dispatch()
            tasks = [
                active.task
                for active in self._running.values()
                if active.task is not None and not active.task.done()
            ]
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
                continue
            if not self._queue:
                break
            if not self._running:
                # Nothing can make progress (should only happen for an empty
                # loop or a queue that was cancelled concurrently); stop rather
                # than spin forever.
                break
        if self._callback_tasks:
            await asyncio.gather(*list(self._callback_tasks), return_exceptions=True)

    # ----------------------------------------------------------------- helpers

    def _can_start(self, agent_id: str, user_id: str, max_concurrency: int) -> bool:
        return (
            len(self._running) < self.global_limit
            and self._agent_running.get(agent_id, 0) < max_concurrency
            and self._user_running.get(user_id, 0) < self.per_user_limit
        )

    def _dispatch(self) -> None:
        if not self._queue:
            return
        # FIFO is preserved among runnable items: a later task only starts when
        # its own agent/user has a free slot.  If one user's head-of-line task
        # is blocked by the per-user limit, other users may still use the
        # agent's idle capacity instead of waiting behind it.
        for execution_id, item in list(self._queue.items()):
            if not self._can_start(item.agent_id, item.user_id, item.max_concurrency):
                continue
            del self._queue[execution_id]
            self._dec_agent_queued(item.agent_id)
            self._start(item)

    def _start(self, item: _Queued) -> None:
        active = _Active(
            execution_id=item.execution_id,
            agent_id=item.agent_id,
            user_id=item.user_id,
            max_concurrency=item.max_concurrency,
            on_started=item.on_started,
        )
        self._running[item.execution_id] = active
        self._agent_running[item.agent_id] = (
            self._agent_running.get(item.agent_id, 0) + 1
        )
        self._user_running[item.user_id] = self._user_running.get(item.user_id, 0) + 1
        self._touch(item.agent_id)
        active.task = asyncio.create_task(self._run(active, item.runner))

    async def _run(self, active: _Active, runner: Runner) -> None:
        try:
            if active.on_started is not None:
                await self._safe_callback(active.on_started)
            await runner()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - one failing execution must not stop the queue
            logger.exception(
                "execution runner failed", extra={"execution_id": active.execution_id}
            )
        finally:
            self._release(active)
            self._dispatch()

    def _release(self, active: _Active) -> None:
        if active.released:
            return
        active.released = True
        self._running.pop(active.execution_id, None)
        self._agent_running[active.agent_id] = max(
            0, self._agent_running.get(active.agent_id, 1) - 1
        )
        self._user_running[active.user_id] = max(
            0, self._user_running.get(active.user_id, 1) - 1
        )
        self._touch(active.agent_id)

    def _dec_agent_queued(self, agent_id: str) -> None:
        self._agent_queued[agent_id] = max(0, self._agent_queued.get(agent_id, 1) - 1)
        if self._agent_queued[agent_id] == 0:
            self._agent_queued.pop(agent_id, None)

    def _touch(self, agent_id: str) -> None:
        self._updated_at[agent_id] = datetime.now(UTC)

    def _spawn_callback(self, callback: Callback) -> None:
        task = asyncio.create_task(self._safe_callback(callback))
        self._callback_tasks.add(task)
        task.add_done_callback(self._callback_tasks.discard)

    @staticmethod
    async def _safe_callback(callback: Callback) -> None:
        try:
            await callback()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - status callbacks are advisory
            logger.exception("scheduler callback failed")


_scheduler: ExecutionScheduler | None = None


def get_scheduler() -> ExecutionScheduler:
    global _scheduler
    if _scheduler is None:
        settings = get_settings()
        _scheduler = ExecutionScheduler(
            global_limit=settings.execution_global_max_concurrency,
            per_user_limit=settings.execution_user_max_concurrency,
        )
    return _scheduler


def configure_scheduler(scheduler: ExecutionScheduler | None) -> None:
    """Replace the process-wide scheduler (tests / embedding)."""

    global _scheduler
    _scheduler = scheduler


__all__ = [
    "ExecutionScheduler",
    "SchedulerStats",
    "configure_scheduler",
    "get_scheduler",
]
