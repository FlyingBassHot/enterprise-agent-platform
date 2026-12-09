"""In-process wakeup signal for the job worker.

Enqueueing with ``commit=True`` sets the event so the worker does not wait for
the next poll.  Outbox enqueues (``commit=False``) belong to the caller's
transaction; callers should call :func:`wake_jobs` after their commit if they
want immediate dispatch (the poll loop is the fallback).

Events are kept per running event loop: the application has one loop, but
tests create a fresh loop per case and an ``asyncio.Event`` must never be
awaited from a different loop than the one that created it.
"""

from __future__ import annotations

import asyncio
import weakref

_EVENTS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Event] = (
    weakref.WeakKeyDictionary()
)


def _event() -> asyncio.Event:
    loop = asyncio.get_running_loop()
    event = _EVENTS.get(loop)
    if event is None:
        event = asyncio.Event()
        _EVENTS[loop] = event
    return event


def wake_jobs() -> None:
    try:
        _event().set()
    except RuntimeError:  # no running loop (sync caller)
        return


async def wait_for_jobs(timeout: float) -> bool:
    event = _event()
    try:
        await asyncio.wait_for(event.wait(), timeout=timeout)
        return True
    except TimeoutError:
        return False
    finally:
        event.clear()
