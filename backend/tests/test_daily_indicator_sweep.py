"""Tests for the pending-indicator sweep and its daily-update hook.

The sweep (``_run_indicator_sweep``) writes indicators for the newest
session right after the daily bhavcopy insert, so RSI is available
before the alert cycle runs instead of waiting for the next cron.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool


class MemoryDB(SimpleNamespace):
    Session: sessionmaker
    engine: object


@pytest.fixture
def memory_db(monkeypatch) -> MemoryDB:
    """In-memory schema with every module the sweep touches bound to it."""
    from app.database import Base
    import app.models  # noqa: F401
    import app.models.system_config  # noqa: F401

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)

    import app.services.indicators as indicators

    monkeypatch.setattr("app.database._SyncSessionLocal", session_factory)
    monkeypatch.setattr(indicators, "_SyncSessionLocal", session_factory)

    db = MemoryDB(Session=session_factory, engine=engine)
    yield db
    engine.dispose()


def _daily(symbol: str, day: date, close: float):
    from app.models.ticker import TickerDaily

    return TickerDaily(
        symbol=symbol,
        date=day,
        series="EQ",
        open=close,
        high=close + 1.0,
        low=close - 1.0,
        close=close,
        volume=1000,
        value=close * 1000,
        source="test",
        indicators_updated_at=None,
    )


def test_sweep_computes_pending_indicators(memory_db, monkeypatch):
    from app.models.ticker import TickerDaily
    from app.services.data_sync.indicators import _run_indicator_sweep
    from app.services.indicators import _compute_series_indicators

    closes = [100.0 + i for i in range(80)]
    start = date(2026, 1, 5)
    with memory_db.Session() as db:
        for i, close in enumerate(closes):
            db.add(_daily("AAA", start + timedelta(days=i), close))
        db.commit()

    monkeypatch.setattr("app.jobs.runner.update_job_status_sync", lambda *a, **k: None)
    monkeypatch.setattr(
        "app.workers.notification_cycles._ticker_indicator_notification_cycle",
        lambda: None,
    )

    _run_indicator_sweep(job_key="job.ticker_indicators")

    with memory_db.Session() as db:
        rows = list(
            db.execute(select(TickerDaily).order_by(TickerDaily.date.asc())).scalars()
        )
    assert rows, "seeded rows were not found"
    assert all(row.indicators_updated_at is not None for row in rows)
    expected = _compute_series_indicators(
        closes,
        [c + 1.0 for c in closes],
        [c - 1.0 for c in closes],
        [1000] * len(closes),
    )[-1]["rsi_14"]
    assert rows[-1].rsi_14 == pytest.approx(expected, abs=1e-6)


def test_finish_daily_update_runs_sweep_then_alerts_then_scores(monkeypatch):
    from app.services.data_sync import daily

    calls: list[str] = []
    sweep_calls: list[dict] = []

    def record_sweep(**kwargs):
        sweep_calls.append(kwargs)
        calls.append("sweep")

    monkeypatch.setattr(
        "app.services.data_sync.indicators._run_indicator_sweep",
        record_sweep,
    )
    monkeypatch.setattr(
        "app.workers.notification_cycles._ticker_indicator_notification_cycle",
        lambda: calls.append("alerts"),
    )
    monkeypatch.setattr(
        "app.services.data_sync.scores._ticker_scores_sync",
        lambda: calls.append("scores"),
    )
    monkeypatch.setattr("app.jobs.runner.update_job_status_sync", lambda *a, **k: None)

    daily._finish_daily_update(True)

    assert calls == ["sweep", "alerts", "scores"]
    assert sweep_calls[0]["notify"] is False
    assert sweep_calls[0]["job_key"] != "job.ticker_daily_update"


def test_finish_daily_update_runs_scores_when_sweep_fails(monkeypatch):
    from app.services.data_sync import daily

    calls: list[str] = []

    def fail(**kwargs):
        raise RuntimeError("sweep failed")

    monkeypatch.setattr("app.services.data_sync.indicators._run_indicator_sweep", fail)
    monkeypatch.setattr(
        "app.workers.notification_cycles._ticker_indicator_notification_cycle",
        lambda: None,
    )
    monkeypatch.setattr(
        "app.services.data_sync.scores._ticker_scores_sync",
        lambda: calls.append("scores"),
    )
    monkeypatch.setattr("app.jobs.runner.update_job_status_sync", lambda *a, **k: None)

    daily._finish_daily_update(True)

    assert calls == ["scores"]


def test_finish_daily_update_skips_sweep_without_inserts(monkeypatch):
    from app.services.data_sync import daily

    calls: list[str] = []
    monkeypatch.setattr(
        "app.services.data_sync.indicators._run_indicator_sweep",
        lambda **kwargs: calls.append("sweep"),
    )
    monkeypatch.setattr("app.jobs.runner.update_job_status_sync", lambda *a, **k: None)

    daily._finish_daily_update(False)

    assert calls == []


def test_sweep_picks_up_only_the_newest_pending_row(memory_db, monkeypatch):
    """Older rows keep their stamp. Only the new candle is recomputed."""
    from app.models.ticker import TickerDaily
    from app.services.data_sync.indicators import _run_indicator_sweep

    closes = [100.0 + i for i in range(80)]
    start = date(2026, 1, 5)
    with memory_db.Session() as db:
        for i, close in enumerate(closes):
            row = _daily("BBB", start + timedelta(days=i), close)
            row.indicators_updated_at = datetime.combine(row.date, time(23, 0))
            db.add(row)
        db.commit()

    with memory_db.Session() as db:
        last = db.execute(
            select(TickerDaily).order_by(TickerDaily.date.desc()).limit(1)
        ).scalar_one()
        last.indicators_updated_at = None
        db.commit()

    monkeypatch.setattr("app.jobs.runner.update_job_status_sync", lambda *a, **k: None)
    monkeypatch.setattr(
        "app.workers.notification_cycles._ticker_indicator_notification_cycle",
        lambda: None,
    )

    _run_indicator_sweep(job_key="job.ticker_indicators")

    with memory_db.Session() as db:
        rows = list(
            db.execute(select(TickerDaily).order_by(TickerDaily.date.asc())).scalars()
        )
    assert all(row.indicators_updated_at is not None for row in rows)
    assert rows[-1].rsi_14 is not None
