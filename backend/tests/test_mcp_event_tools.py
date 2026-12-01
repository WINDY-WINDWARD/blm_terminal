"""Regression tests for MCP event-calendar tools under a running event loop.

The tools are async and run inside FastAPI's event loop. They must await the
async cache helpers, never the synchronous wrappers that call ``asyncio.run``.
"""

import app.routers.announcements as announcements
from app.mcp_server import get_recent_announcements, get_upcoming_events


class _EventItem:
    def __init__(self, symbol: str, date: str) -> None:
        self.symbol = symbol
        self.date = date

    def model_dump(self) -> dict:
        return {"symbol": self.symbol, "date": self.date}


async def test_upcoming_events_awaits_async_cache(monkeypatch) -> None:
    calls: list[str] = []

    async def fake_calendar():
        calls.append("calendar")
        return [_EventItem("RELIANCE", "01-Jan-2099")]

    monkeypatch.setattr(announcements, "aget_event_calendar_cached", fake_calendar)

    result = await get_upcoming_events("reliance")

    assert calls == ["calendar"]
    assert result == {"events": [{"symbol": "RELIANCE", "date": "01-Jan-2099"}]}


async def test_upcoming_events_drops_past_dates(monkeypatch) -> None:
    async def fake_calendar():
        return [
            _EventItem("RELIANCE", "01-Jan-2000"),
            _EventItem("RELIANCE", "01-Jan-2099"),
        ]

    monkeypatch.setattr(announcements, "aget_event_calendar_cached", fake_calendar)

    result = await get_upcoming_events("RELIANCE")

    assert [event["date"] for event in result["events"]] == ["01-Jan-2099"]


async def test_recent_announcements_awaits_async_cache(monkeypatch) -> None:
    calls: list[str] = []

    async def fake_past():
        calls.append("past")
        return [
            _EventItem("RELIANCE", "01-Jan-2026"),
            _EventItem("TCS", "02-Jan-2026"),
        ]

    monkeypatch.setattr(announcements, "aget_past_results_cached", fake_past)

    result = await get_recent_announcements("reliance")

    assert calls == ["past"]
    assert result == {"announcements": [{"symbol": "RELIANCE", "date": "01-Jan-2026"}]}
