import pytest

from app.services import watchdogs


@pytest.mark.asyncio
async def test_run_all_watchdogs_isolates_failures(monkeypatch):
    async def ok_check():
        return watchdogs._result("test.ok", "OK check", "Test", "ok", "works")

    async def bad_check():
        raise RuntimeError("upstream blocked")

    monkeypatch.setattr(
        watchdogs,
        "CHECKS",
        [("test.ok", "OK check", "Test", ok_check), ("test.bad", "Bad check", "Test", bad_check)],
    )
    run = await watchdogs.run_all_watchdogs()
    by_id = {r["id"]: r for r in run["results"]}
    assert run["overall_status"] == "critical"
    assert by_id["test.ok"]["status"] == "ok"
    assert by_id["test.bad"]["status"] == "critical"
    assert "upstream blocked" in by_id["test.bad"]["summary"]
    assert run["counts"] == {"ok": 1, "warning": 0, "critical": 1}


@pytest.mark.asyncio
async def test_watchdog_timeout_marks_critical(monkeypatch):
    async def slow_check():
        import asyncio

        await asyncio.sleep(5)

    monkeypatch.setattr(watchdogs, "CHECK_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(watchdogs, "CHECKS", [("test.slow", "Slow check", "Test", slow_check)])
    run = await watchdogs.run_all_watchdogs()
    assert run["results"][0]["status"] == "critical"
    assert "timed out" in run["results"][0]["summary"].lower()
