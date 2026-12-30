"""In-flight request coalescing registry.

Prevents duplicate concurrent upstream requests for the same symbol/resource
from multiple widgets (e.g. Chart + Screener).

State is kept per running event loop. The backend runs async code on the main
uvicorn loop and on per-thread worker loops, and an ``asyncio.Semaphore`` or
``asyncio.Task`` is bound to the loop that created it. Sharing one global
semaphore across loops raises "bound to a different event loop".
"""
from __future__ import annotations

import asyncio
from typing import Any, Callable, Coroutine

# loop id -> (loop object, semaphore, in-flight tasks)
_loop_states: dict[int, tuple[asyncio.AbstractEventLoop, asyncio.Semaphore, dict[str, asyncio.Task]]] = {}


def _get_state() -> tuple[asyncio.Semaphore, dict[str, asyncio.Task]]:
    """Return the semaphore and in-flight map owned by the running loop."""
    loop = asyncio.get_running_loop()
    key = id(loop)
    state = _loop_states.get(key)
    if state is None or state[0] is not loop:
        state = (loop, asyncio.Semaphore(5), {})
        _loop_states[key] = state
    return state[1], state[2]


async def coalesce(key: str, coro_fn: Callable[[], Coroutine[Any, Any, Any]]) -> Any:
    """Coalesce concurrent calls with the same key into one execution per loop."""
    semaphore, in_flight = _get_state()
    task = in_flight.get(key)
    if task is not None and not task.done():
        return await task

    async def _runner():
        async with semaphore:
            return await coro_fn()

    task = asyncio.create_task(_runner())
    in_flight[key] = task
    try:
        return await task
    finally:
        if in_flight.get(key) is task:
            in_flight.pop(key, None)
