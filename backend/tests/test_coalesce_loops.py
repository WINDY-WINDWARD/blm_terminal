import asyncio

from app.services.coalesce import coalesce


async def _call_in_current_loop():
    async def work():
        await asyncio.sleep(0)
        return "ok"

    return await coalesce("same-key-across-loops", work)


def test_coalesce_works_across_separate_event_loops():
    # Each asyncio.run creates a new loop. The old module-level semaphore
    # failed on the second loop with "bound to a different event loop".
    assert asyncio.run(_call_in_current_loop()) == "ok"
    assert asyncio.run(_call_in_current_loop()) == "ok"


def test_coalesce_works_inside_thread_loop():
    import threading

    result = {}

    def runner():
        result["value"] = asyncio.run(_call_in_current_loop())

    thread = threading.Thread(target=runner)
    thread.start()
    thread.join(timeout=5)
    assert result.get("value") == "ok"
