from __future__ import annotations

import asyncio

import pytest

from app.modules.execution.scheduler import ExecutionScheduler, configure_scheduler


async def _wait_until(predicate, *, timeout: float = 2.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() >= deadline:
            raise AssertionError("condition not reached before timeout")
        await asyncio.sleep(0.005)


@pytest.fixture(autouse=True)
async def _reset_scheduler():
    configure_scheduler(None)
    yield
    configure_scheduler(None)


def _blocked_runner(started: list[str], name: str, gate: asyncio.Event):
    async def runner() -> None:
        started.append(name)
        await gate.wait()

    return runner


async def test_agent_concurrency_limit_is_enforced_with_fifo_queue() -> None:
    scheduler = ExecutionScheduler(global_limit=10, per_user_limit=10)
    gate = asyncio.Event()
    started: list[str] = []
    active = 0
    peak = 0

    def make(name: str):
        async def runner() -> None:
            nonlocal active, peak
            started.append(name)
            active += 1
            peak = max(peak, active)
            try:
                await gate.wait()
            finally:
                active -= 1

        return runner

    for name in ("e1", "e2", "e3"):
        assert await scheduler.submit(
            name,
            agent_id="agent-a",
            user_id="user-a",
            runner=make(name),
            max_concurrency=2,
            max_queue_size=5,
        )

    await _wait_until(lambda: len(started) == 2)
    stats = scheduler.snapshot("agent-a")
    assert stats.running == 2
    assert stats.queued == 1
    assert stats.max_concurrency == 2

    gate.set()
    await scheduler.drain()

    assert started == ["e1", "e2", "e3"]
    assert peak == 2
    assert scheduler.snapshot("agent-a").running == 0
    assert scheduler.snapshot("agent-a").queued == 0


async def test_admit_and_submit_return_false_when_queue_is_full() -> None:
    scheduler = ExecutionScheduler(global_limit=1, per_user_limit=10)
    gate = asyncio.Event()

    assert await scheduler.submit(
        "e1",
        agent_id="agent-a",
        user_id="user-a",
        runner=_blocked_runner([], "e1", gate),
        max_concurrency=1,
        max_queue_size=1,
    )
    assert scheduler.admit(
        agent_id="agent-a", user_id="user-b", max_concurrency=1, max_queue_size=1
    )
    assert await scheduler.submit(
        "e2",
        agent_id="agent-a",
        user_id="user-b",
        runner=_blocked_runner([], "e2", gate),
        max_concurrency=1,
        max_queue_size=1,
    )
    assert not scheduler.admit(
        agent_id="agent-a", user_id="user-c", max_concurrency=1, max_queue_size=1
    )
    assert not await scheduler.submit(
        "e3",
        agent_id="agent-a",
        user_id="user-c",
        runner=_blocked_runner([], "e3", gate),
        max_concurrency=1,
        max_queue_size=1,
    )
    assert scheduler.snapshot("agent-a").queued == 1

    gate.set()
    await scheduler.drain()
    assert scheduler.snapshot("agent-a").running == 0
    assert scheduler.snapshot("agent-a").queued == 0


async def test_fifo_order_within_an_agent() -> None:
    scheduler = ExecutionScheduler(global_limit=10, per_user_limit=10)
    gate = asyncio.Event()
    started: list[str] = []

    for name in ("e1", "e2", "e3", "e4"):
        assert await scheduler.submit(
            name,
            agent_id="agent-a",
            user_id=f"user-{name}",
            runner=_blocked_runner(started, name, gate),
            max_concurrency=1,
            max_queue_size=10,
        )

    await _wait_until(lambda: started == ["e1"])
    assert scheduler.queue_position("e2") == 1
    assert scheduler.queue_position("e3") == 2
    assert scheduler.queue_position("e4") == 3

    gate.set()
    await scheduler.drain()
    assert started == ["e1", "e2", "e3", "e4"]


async def test_per_user_limit_queues_but_other_users_progress() -> None:
    scheduler = ExecutionScheduler(global_limit=5, per_user_limit=1)
    gates = {name: asyncio.Event() for name in ("e1", "e2", "e3")}
    started: list[str] = []

    def runner(name: str):
        async def run() -> None:
            started.append(name)
            await gates[name].wait()

        return run

    for name, user in (("e1", "user-a"), ("e2", "user-a"), ("e3", "user-b")):
        assert await scheduler.submit(
            name,
            agent_id="agent-a",
            user_id=user,
            runner=runner(name),
            max_concurrency=5,
            max_queue_size=5,
        )

    await _wait_until(lambda: set(started) == {"e1", "e3"})
    assert "e2" not in started
    assert scheduler.snapshot("agent-a").running == 2
    assert scheduler.snapshot("agent-a").queued == 1

    gates["e1"].set()
    await _wait_until(lambda: "e2" in started)

    gates["e2"].set()
    gates["e3"].set()
    await scheduler.drain()
    assert scheduler.snapshot("agent-a").running == 0


async def test_cancel_removes_queued_and_cancels_running() -> None:
    scheduler = ExecutionScheduler(global_limit=5, per_user_limit=10)
    gate = asyncio.Event()

    assert await scheduler.submit(
        "e1",
        agent_id="agent-a",
        user_id="user-a",
        runner=_blocked_runner([], "e1", gate),
        max_concurrency=1,
        max_queue_size=5,
    )
    assert await scheduler.submit(
        "e2",
        agent_id="agent-a",
        user_id="user-b",
        runner=_blocked_runner([], "e2", gate),
        max_concurrency=1,
        max_queue_size=5,
    )
    await _wait_until(lambda: scheduler.snapshot("agent-a").running == 1)

    assert scheduler.queue_position("e2") == 1
    assert await scheduler.cancel("e2") is True
    assert scheduler.queue_position("e2") is None
    assert scheduler.snapshot("agent-a").queued == 0
    assert await scheduler.cancel("missing") is False

    assert await scheduler.cancel("e1") is True
    await _wait_until(lambda: scheduler.snapshot("agent-a").running == 0)
    assert scheduler.snapshot("agent-a").queued == 0


async def test_runner_exception_releases_slots() -> None:
    scheduler = ExecutionScheduler(global_limit=5, per_user_limit=10)
    gate = asyncio.Event()
    started: list[str] = []

    async def boom() -> None:
        raise RuntimeError("runner exploded")

    assert await scheduler.submit(
        "e1",
        agent_id="agent-a",
        user_id="user-a",
        runner=boom,
        max_concurrency=1,
        max_queue_size=5,
    )
    assert await scheduler.submit(
        "e2",
        agent_id="agent-a",
        user_id="user-b",
        runner=_blocked_runner(started, "e2", gate),
        max_concurrency=1,
        max_queue_size=5,
    )

    await _wait_until(lambda: started == ["e2"])
    assert scheduler.snapshot("agent-a").running == 1

    gate.set()
    await scheduler.drain()
    assert scheduler.snapshot("agent-a").running == 0
    assert scheduler.snapshot("agent-a").queued == 0


async def test_callback_failures_do_not_break_execution() -> None:
    scheduler = ExecutionScheduler(global_limit=1, per_user_limit=10)
    release = asyncio.Event()
    started: list[str] = []
    finished = asyncio.Event()

    async def bad_callback() -> None:
        raise RuntimeError("callback exploded")

    async def first() -> None:
        started.append("e1")
        await release.wait()

    async def second() -> None:
        started.append("e2")
        finished.set()

    assert await scheduler.submit(
        "e1",
        agent_id="agent-a",
        user_id="user-a",
        runner=first,
        max_concurrency=1,
        max_queue_size=5,
    )
    assert await scheduler.submit(
        "e2",
        agent_id="agent-a",
        user_id="user-b",
        runner=second,
        max_concurrency=1,
        max_queue_size=5,
        on_queued=bad_callback,
        on_started=bad_callback,
    )
    await _wait_until(lambda: scheduler.snapshot("agent-a").queued == 1)

    release.set()
    await asyncio.wait_for(finished.wait(), timeout=2)
    await scheduler.drain()
    assert started == ["e1", "e2"]


async def test_drain_waits_for_all_work() -> None:
    scheduler = ExecutionScheduler(global_limit=2, per_user_limit=10)
    completed: list[str] = []

    def make(name: str):
        async def runner() -> None:
            await asyncio.sleep(0.01)
            completed.append(name)

        return runner

    for name in ("e1", "e2", "e3"):
        assert await scheduler.submit(
            name,
            agent_id="agent-a",
            user_id=f"user-{name}",
            runner=make(name),
            max_concurrency=2,
            max_queue_size=5,
        )

    await scheduler.drain()
    assert sorted(completed) == ["e1", "e2", "e3"]
    assert scheduler.stats() == {
        "agent-a": scheduler.snapshot("agent-a"),
    }
    assert scheduler.snapshot("agent-a").running == 0
    assert scheduler.snapshot("agent-a").queued == 0


async def test_duplicate_execution_id_is_rejected_while_tracked() -> None:
    scheduler = ExecutionScheduler(global_limit=2, per_user_limit=10)
    gate = asyncio.Event()
    runner = _blocked_runner([], "e1", gate)

    assert await scheduler.submit(
        "e1",
        agent_id="agent-a",
        user_id="user-a",
        runner=runner,
        max_concurrency=1,
        max_queue_size=5,
    )
    assert not await scheduler.submit(
        "e1",
        agent_id="agent-a",
        user_id="user-a",
        runner=runner,
        max_concurrency=1,
        max_queue_size=5,
    )
    gate.set()
    await scheduler.drain()
