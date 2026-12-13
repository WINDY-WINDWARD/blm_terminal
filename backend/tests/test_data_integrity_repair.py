"""Regression tests for the automatic post-update data repair.

These tests pin the behavior that the installer cannot show:

- Return windows are anchored to the stored trading calendar, not to row
  offsets. A missing anchor is a miss, never a fallback.
- The score batch filters invalid rows, filters the EQ series and records
  the data anchor (``price_asof``).
- Only new indicator rows are written, but the indicator series is still
  computed from the full history.
- Maintenance state survives a restart, resumes at the failed stage and
  stops after three failed starts.
- Overdue cron triggers move to now on every start.
- The startup pipeline runs maintenance after the stock universe and before
  the backfill, then skips the duplicate stages.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

class MemoryDB(SimpleNamespace):
    Session: sessionmaker
    engine: object


@pytest.fixture
def memory_db(monkeypatch) -> MemoryDB:
    """In-memory schema with every module bound to it."""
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

    import app.services.data_sync.gap_fill as gap_fill
    import app.services.data_sync.health as health
    import app.services.data_sync.maintenance as maintenance
    import app.services.data_sync.score_integrity as score_integrity
    import app.services.data_sync._scores_batch as scores_batch
    import app.services.indicators as indicators

    for module in (gap_fill, health, maintenance, score_integrity, scores_batch, indicators):
        monkeypatch.setattr(module, "_SyncSessionLocal", session_factory)

    db = MemoryDB(Session=session_factory, engine=engine)
    yield db
    engine.dispose()


def _daily(
    symbol: str,
    day: date,
    close: float = 100.0,
    *,
    series: str = "EQ",
    indicators_updated_at: datetime | None = None,
):
    from app.models.ticker import TickerDaily

    return TickerDaily(
        symbol=symbol,
        date=day,
        series=series,
        open=close,
        high=close + 1.0,
        low=close - 1.0,
        close=close,
        volume=1000,
        value=close * 1000,
        source="test",
        indicators_updated_at=indicators_updated_at,
    )


def _sessions(count: int, start: date = date(2026, 1, 5)) -> list[date]:
    return [start + timedelta(days=i) for i in range(count)]


# ---------------------------------------------------------------------------
# Calendar anchors
# ---------------------------------------------------------------------------


class TestCalendarAnchors:
    def test_anchor_date_uses_calendar_index(self):
        from app.services.data_sync.score_integrity import anchor_date, calendar_index

        cal = _sessions(30)
        pos = calendar_index(cal)
        assert anchor_date(cal, pos, cal[20], 5) == cal[15]
        assert anchor_date(cal, pos, cal[3], 5) is None
        assert anchor_date(cal, pos, date(1999, 1, 1), 5) is None

    def test_missing_anchor_is_a_miss_and_never_falls_back(self):
        from app.services.data_sync.score_integrity import compute_symbol_returns

        cal = _sessions(10)
        # The 1W anchor for the last session is cal[4].  Remove it.
        sym_dates = [d for d in cal if d != cal[4]]
        closes = [100.0 + i for i in range(len(sym_dates))]

        returns, misses, price_asof = compute_symbol_returns(sym_dates, closes, cal)

        assert returns["return_1w"] is None
        assert returns["return_1d"] is not None
        # 1w, 1m, 3m, 6m and 1y cannot resolve.
        assert misses == 5
        assert price_asof == cal[-1]

    def test_return_values_compare_to_anchor_close(self):
        from app.services.data_sync.score_integrity import compute_symbol_returns

        cal = _sessions(30)
        closes = [100.0 + i for i in range(30)]
        returns, misses, price_asof = compute_symbol_returns(cal, closes, cal)

        assert misses == 3
        assert price_asof == cal[-1]
        assert returns["return_1d"] == pytest.approx((129 - 128) / 128 * 100)
        assert returns["return_1w"] == pytest.approx((129 - 124) / 124 * 100)
        assert returns["return_1m"] == pytest.approx((129 - 109) / 109 * 100)

    def test_empty_series_returns_all_none(self):
        from app.services.data_sync.score_integrity import compute_symbol_returns

        returns, misses, price_asof = compute_symbol_returns([], [], _sessions(10))
        assert all(value is None for value in returns.values())
        assert misses == 0
        assert price_asof is None


class TestCleanFrame:
    def test_drops_invalid_closes_and_dedups_last_wins(self):
        from app.services.data_sync.score_integrity import clean_frame

        d1, d2 = date(2026, 1, 5), date(2026, 1, 6)
        rows = [
            {"symbol": "A", "date": d1, "close": 10.0, "volume": 1},
            {"symbol": "A", "date": d1, "close": 12.0, "volume": 2},
            {"symbol": "A", "date": d2, "close": 0},
            {"symbol": "B", "date": d2, "close": None},
            {"symbol": "B", "date": d1, "close": 5.0},
        ]

        cleaned = clean_frame(rows)

        assert [(r["symbol"], r["date"]) for r in cleaned] == [("A", d1), ("B", d1)]
        assert cleaned[0]["close"] == 12.0
        assert cleaned[0]["volume"] == 2

    def test_empty_frame(self):
        from app.services.data_sync.score_integrity import clean_frame

        assert clean_frame([]) == []


# ---------------------------------------------------------------------------
# Gap selection
# ---------------------------------------------------------------------------


class TestGapSelection:
    def test_recent_weekdays_skips_weekend(self):
        from app.services.data_sync.gap_fill import recent_weekdays

        # 2026-12-13 is a Sunday.
        days = recent_weekdays(5, end=date(2026, 12, 13))
        assert days[0] == date(2026, 12, 11)
        assert days[1] == date(2026, 12, 10)
        assert all(d.weekday() < 5 for d in days)
        assert recent_weekdays(0) == []

    def test_find_daily_gap_dates_selects_partial_sessions(self, memory_db):
        from app.services.data_sync.gap_fill import (
            find_daily_gap_dates,
            recent_weekdays,
        )

        candidates = recent_weekdays(5)
        with memory_db.Session() as db:
            for i in range(3):
                db.add(_daily(f"SYM{i}", candidates[0]))
            db.add(_daily("SYM0", candidates[1]))
            db.commit()

        gaps = find_daily_gap_dates(lookback=5, min_rows=3)

        # The newest session is complete. Only the partial session is
        # selected. Empty older dates are not, because they are before the
        # latest stored session.
        assert gaps == [candidates[1]]

    def test_find_daily_gap_dates_selects_missing_sessions_after_latest(
        self, memory_db, monkeypatch
    ):
        from app.services.data_sync import gap_fill

        candidates = gap_fill.recent_weekdays(5)
        monkeypatch.setattr(gap_fill, "_bhavcopy_ready", lambda day: True)

        with memory_db.Session() as db:
            for i in range(3):
                db.add(_daily(f"SYM{i}", candidates[3]))
            db.commit()

        gaps = gap_fill.find_daily_gap_dates(lookback=5, min_rows=3)

        assert gaps == sorted(candidates[:3])

    def test_find_daily_gap_dates_skips_known_empty_dates(self, memory_db):
        from app.services.data_sync import gap_fill

        candidates = gap_fill.recent_weekdays(5)
        gap_fill._record_empty_date(candidates[1])

        with memory_db.Session() as db:
            for i in range(3):
                db.add(_daily(f"SYM{i}", candidates[3]))
            db.commit()

        gaps = gap_fill.find_daily_gap_dates(lookback=5, min_rows=3)

        assert candidates[1] not in gaps

    def test_find_daily_gap_dates_bootstraps_empty_db(self, memory_db, monkeypatch):
        from app.services.data_sync import gap_fill

        monkeypatch.setattr(gap_fill, "_bhavcopy_ready", lambda day, now=None: True)

        gaps = gap_fill.find_daily_gap_dates(lookback=5)

        # Oldest first, so the cap advances through the whole window. The
        # window is calendar days, not a weekday count.
        window_start = date.today() - timedelta(days=gap_fill.PARTIAL_LOOKBACK_DAYS)
        window = [d for d in gap_fill.recent_weekdays(90) if d >= window_start]
        assert gaps == sorted(window)[:5]

    def test_find_daily_gap_dates_selects_fully_missing_middle_session(
        self, memory_db
    ):
        from app.services.data_sync import gap_fill

        candidates = gap_fill.recent_weekdays(10)
        with memory_db.Session() as db:
            for index, day in enumerate(candidates):
                if index == 2:
                    continue
                for i in range(3):
                    db.add(_daily(f"SYM{i}", day))
            db.commit()

        gaps = gap_fill.find_daily_gap_dates(lookback=5, min_rows=3)

        assert gaps == [candidates[2]]

    def test_find_daily_gap_dates_caps_a_long_absence_oldest_first(self, memory_db):
        from app.services.data_sync import gap_fill

        candidates = gap_fill.recent_weekdays(21)
        with memory_db.Session() as db:
            for i in range(3):
                db.add(_daily(f"SYM{i}", candidates[20]))
            db.commit()

        gaps = gap_fill.find_daily_gap_dates(lookback=10, min_rows=3)

        # Ten of the twenty missing sessions, the oldest, so the next run
        # continues from a later date.
        assert gaps == sorted(candidates[10:20])

    def test_gap_fill_keeps_failed_fetch_out_of_empty_dates(
        self, memory_db, monkeypatch
    ):
        import app.services.checkpoint_service as checkpoint
        from app.services.data_sync import gap_fill
        from app.services import ticker_warehouse

        d1, d2 = date(2026, 3, 2), date(2026, 3, 3)
        saved: list[str] = []
        cleared: list[str] = []
        monkeypatch.setattr(gap_fill, "find_daily_gap_dates", lambda: [d1, d2])
        monkeypatch.setattr(checkpoint, "get_checkpoint", lambda task: (None, None))
        monkeypatch.setattr(
            checkpoint,
            "set_checkpoint",
            lambda task, last_symbol=None, cursor_info=None: saved.append(last_symbol),
        )
        monkeypatch.setattr(checkpoint, "clear_checkpoint", lambda task: cleared.append(task))

        def fetch(day, strict=False):
            # A failed request must raise under strict=True. A real empty
            # bhavcopy file returns 0 without an error.
            if day == d2.strftime("%d-%m-%Y") and strict:
                raise RuntimeError("network down")
            return 0

        monkeypatch.setattr(ticker_warehouse, "bulk_update_via_bhavcopy", fetch)
        monkeypatch.setattr(
            "app.jobs.runner.update_job_status_sync", lambda *a, **k: None
        )

        gap_fill._ticker_daily_gap_fill_sync()

        # Only the real empty file is remembered as a holiday.
        assert gap_fill._load_empty_dates() == {d1}
        # A failed fetch must not advance the checkpoint past that date,
        # and the checkpoint must survive for the next run.
        assert saved == [d1.isoformat()]
        assert cleared == []

    def test_bhavcopy_ready_waits_for_market_close(self):
        from app.services.data_sync.gap_fill import _bhavcopy_ready

        day = date(2026, 12, 11)  # Friday
        assert not _bhavcopy_ready(day, now=datetime(2026, 12, 11, 9, 0))
        assert _bhavcopy_ready(day, now=datetime(2026, 12, 11, 18, 0))
        assert _bhavcopy_ready(day - timedelta(days=1), now=datetime(2026, 12, 11, 9, 0))

    def test_find_internal_gap_symbols(self, memory_db):
        from app.services.data_sync.gap_fill import find_internal_gap_symbols

        d0, d1, d2 = date(2026, 2, 2), date(2026, 2, 3), date(2026, 2, 4)
        with memory_db.Session() as db:
            for day in (d0, d1, d2):
                db.add(_daily("AAA", day))
            db.add(_daily("BBB", d0))
            db.add(_daily("BBB", d2))
            db.commit()

        assert find_internal_gap_symbols(lookback_sessions=60) == ["BBB"]

    def test_gap_fill_resumes_after_checkpoint(self, memory_db, monkeypatch):
        import app.services.checkpoint_service as checkpoint
        from app.services.data_sync import gap_fill
        from app.services import ticker_warehouse

        d1, d2, d3 = date(2026, 3, 2), date(2026, 3, 3), date(2026, 3, 4)
        fetched: list[str] = []
        statuses: list[tuple] = []
        saved: list[tuple[str, str]] = []
        cleared: list[str] = []

        monkeypatch.setattr(gap_fill, "find_daily_gap_dates", lambda: [d1, d2, d3])
        monkeypatch.setattr(
            checkpoint, "get_checkpoint", lambda task: ("x", d2.isoformat())
        )
        monkeypatch.setattr(
            checkpoint,
            "set_checkpoint",
            lambda task, last_symbol=None, cursor_info=None: saved.append(
                (task, cursor_info)
            ),
        )
        monkeypatch.setattr(
            checkpoint, "clear_checkpoint", lambda task: cleared.append(task)
        )
        monkeypatch.setattr(
            ticker_warehouse,
            "bulk_update_via_bhavcopy",
            lambda day, strict=False: fetched.append(day) or 10,
        )
        monkeypatch.setattr(
            "app.jobs.runner.update_job_status_sync",
            lambda *a, **k: statuses.append(a),
        )

        gap_fill._ticker_daily_gap_fill_sync()

        assert fetched == [d3.strftime("%d-%m-%Y")]
        assert saved == [(gap_fill.CHECKPOINT_TASK, d3.isoformat())]
        assert cleared == [gap_fill.CHECKPOINT_TASK]
        assert statuses[-1][:2] == (gap_fill.JOB_KEY, "idle")


# ---------------------------------------------------------------------------
# Score batch
# ---------------------------------------------------------------------------


class TestScoreBatch:
    def test_batch_records_anchor_and_filters_rows(self, memory_db, monkeypatch):
        from app.services.data_sync import _scores_batch
        from app.services.data_sync.score_integrity import calendar_index

        cal = _sessions(11)
        with memory_db.Session() as db:
            for i, day in enumerate(cal[:10]):
                db.add(_daily("AAA", day, 100.0 + i))
            # Zero close on the newest session is not a valid data anchor.
            db.add(_daily("AAA", cal[10], 0.0))
            # Non-EQ series must never enter the score frame.
            db.add(_daily("AAA", cal[9], 500.0, series="BE"))
            db.commit()

        monkeypatch.setattr(
            _scores_batch, "_screener_snapshot_sync", lambda *a, **k: None
        )
        now = datetime(2026, 1, 20, 18, 0)

        per_symbol, misses = _scores_batch._process_symbol_batch(
            ["AAA"], cal[10], now, cal, calendar_index(cal)
        )

        row = per_symbol["AAA"]
        assert row["price_asof"] == cal[9]
        assert row["frame_rows"] == 10
        assert row["compute_date"] == cal[10]
        assert row["return_1w"] == pytest.approx((109 - 104) / 104 * 100)
        # 1m, 3m, 6m and 1y cannot resolve from ten sessions.
        assert misses == 4


# ---------------------------------------------------------------------------
# Score reconciliation
# ---------------------------------------------------------------------------


class TestReconciliation:
    def test_reconcile_grades_only_requested_symbols(self, memory_db):
        from app.models.ticker import TickerScore
        from app.services.data_sync.score_integrity import (
            compute_symbol_returns,
            reconcile_scores,
        )

        cal = _sessions(30)
        closes = [100.0 + i for i in range(30)]
        returns, _, _ = compute_symbol_returns(cal, closes, cal)

        with memory_db.Session() as db:
            for day, close in zip(cal, closes):
                db.add(_daily("AAA", day, close))
            db.add(
                TickerScore(
                    symbol="AAA",
                    compute_date=cal[-1],
                    computed_at=datetime.now(),
                    **returns,
                )
            )
            # No daily rows and a stored value the writer would never
            # produce. It must not count while the symbol is not requested.
            db.add(
                TickerScore(
                    symbol="BBB",
                    compute_date=cal[-1],
                    computed_at=datetime.now(),
                    return_1d=999.0,
                )
            )
            db.commit()

        filtered = reconcile_scores(
            calendar=cal, symbols=["AAA"], persist_result=False
        )
        full = reconcile_scores(calendar=cal, persist_result=False)

        assert filtered["checked"] == 1
        assert filtered["ok"] is True
        assert full["ok"] is False
        assert full["mismatch_count"] >= 1


# ---------------------------------------------------------------------------
# Indicators
# ---------------------------------------------------------------------------


class TestPendingIndicators:
    def test_only_unprocessed_rows_are_written(self, memory_db):
        from app.models.ticker import TickerDaily
        from app.services.indicators import (
            prepare_daily_indicator_updates,
            prepare_pending_daily_indicator_updates,
        )

        days = _sessions(70)
        with memory_db.Session() as db:
            for i, day in enumerate(days):
                stamp = None if i >= len(days) - 4 else datetime.combine(day, time(18, 0))
                db.add(_daily("ABC", day, 100.0 + i * 0.5, indicators_updated_at=stamp))
            db.commit()
            all_ids = list(
                db.execute(
                    select(TickerDaily.id).where(TickerDaily.symbol == "ABC")
                    .order_by(TickerDaily.date.asc())
                ).scalars()
            )

        pending = prepare_pending_daily_indicator_updates("ABC")
        full = prepare_daily_indicator_updates("ABC")

        assert len(full) == 70
        assert len(pending) == 4
        assert [row["id"] for row in pending] == all_ids[-4:]
        # The series comes from the full history, not from the pending set.
        assert pending[-1]["rsi_14"] is not None

    def test_stale_timestamp_is_rewritten(self, memory_db):
        from app.services.indicators import prepare_pending_daily_indicator_updates

        days = _sessions(30)
        with memory_db.Session() as db:
            for i, day in enumerate(days):
                if i < len(days) - 2:
                    stamp = datetime.combine(day, time(18, 0))
                elif i == len(days) - 2:
                    # A timestamp from before the row date is stale.
                    stamp = datetime.combine(day - timedelta(days=1), time(18, 0))
                else:
                    stamp = None
                db.add(_daily("ABC", day, 100.0 + i, indicators_updated_at=stamp))
            db.commit()

        pending = prepare_pending_daily_indicator_updates("ABC")

        assert len(pending) == 2


# ---------------------------------------------------------------------------
# Maintenance state machine
# ---------------------------------------------------------------------------


def _stub_stages(monkeypatch):
    """Replace every maintenance stage with a recorder."""
    import app.services.data_sync.gap_fill as gap_fill
    import app.services.data_sync.backfill as backfill_mod
    import app.services.data_sync.indicators as ind_mod
    import app.services.data_sync.intraday as intraday_mod
    import app.services.data_sync.maintenance as maintenance
    import app.services.data_sync.scores as scores_mod
    import app.workers.notification_cycles as notif_mod
    from app.services.indicators import INDICATOR_VERSION

    calls: list[tuple[str, object]] = []

    def recorder(name):
        def _fn(*args, **kwargs):
            calls.append((name, (args, kwargs)))
            return None

        return _fn

    monkeypatch.setattr(gap_fill, "find_daily_gap_dates", lambda: [])
    def fill(*args, **kwargs):
        calls.append(("gap_fill", (args, kwargs)))
        return 0

    monkeypatch.setattr(gap_fill, "_ticker_daily_gap_fill_sync", fill)
    monkeypatch.setattr(backfill_mod, "_ticker_backfill_sync", recorder("backfill"))
    monkeypatch.setattr(ind_mod, "_ticker_indicators_sync", recorder("indicators"))

    def rebuild(stage):
        calls.append(("rebuild", stage))
        maintenance.set_maintenance_value("indicator_version", str(INDICATOR_VERSION))

    monkeypatch.setattr(maintenance, "_full_indicator_rebuild", rebuild)
    monkeypatch.setattr(scores_mod, "_ticker_scores_sync", recorder("scores"))
    monkeypatch.setattr(maintenance, "recompute_52w_ranges", recorder("ranges"))
    monkeypatch.setattr(intraday_mod, "_ticker_intraday_update_sync", recorder("intraday"))

    def filings(resume_after=None):
        calls.append(("filings", resume_after))
        return 0, None

    monkeypatch.setattr(maintenance, "sync_watchlist_filings", filings)
    monkeypatch.setattr(maintenance, "guard_future_news", recorder("news"))
    monkeypatch.setattr(
        notif_mod, "_ticker_indicator_notification_cycle", recorder("alerts")
    )
    return calls, maintenance


class TestMaintenanceState:
    def test_defaults_require_one_run(self, memory_db):
        from app.services.data_sync.maintenance import (
            MAINTENANCE_VERSION,
            get_maintenance_status,
        )
        from app.services.indicators import INDICATOR_VERSION

        status = get_maintenance_status()

        assert status["version"] == 0
        assert status["current_version"] == MAINTENANCE_VERSION
        assert status["required"] is True
        assert status["state"] == "pending"
        assert status["stage"] == 0
        assert status["attempts"] == 0
        assert status["indicator_version"] == 0
        assert status["current_indicator_version"] == INDICATOR_VERSION == 2

    def test_short_keys_map_to_system_config(self, memory_db):
        from app.models.system_config import SystemConfig
        from app.services.data_sync.maintenance import (
            get_maintenance_value,
            set_maintenance_value,
        )

        set_maintenance_value("state", "running")
        set_maintenance_value("maintenance.stage", "4")

        assert get_maintenance_value("state") == "running"
        assert get_maintenance_value("maintenance.state") == "running"
        assert get_maintenance_value("stage") == "4"
        with memory_db.Session() as db:
            keys = set(db.execute(select(SystemConfig.key)).scalars())
        assert {"maintenance.state", "maintenance.stage"} <= keys

    def test_stage_done_predicate(self):
        from app.services.data_sync.maintenance import _stage_already_done

        assert _stage_already_done(3, 2) is True
        assert _stage_already_done(3, 3) is False
        assert _stage_already_done(3, 4) is False

    def test_reset_overdue_triggers(self, memory_db):
        from app.models.job import Job
        from app.services.data_sync.maintenance import reset_overdue_triggers

        now = datetime(2026, 6, 1, 12, 0)
        past = now - timedelta(hours=1)
        future = now + timedelta(hours=1)

        def make(key, *, status="waiting", manual=False, enabled=True, when=past):
            return Job(
                job_key=key,
                name=key,
                description="",
                category="test",
                schedule_type="cron",
                next_trigger_at=when,
                status=status,
                is_enabled=enabled,
                is_manual_only=manual,
            )

        with memory_db.Session() as db:
            db.add_all([
                make("waiting"),
                make("idle", status="idle"),
                make("manual", manual=True),
                make("running", status="running"),
                make("future", when=future),
                make("disabled", enabled=False),
            ])
            db.commit()

        assert reset_overdue_triggers(now=now) == 2
        with memory_db.Session() as db:
            rows = {j.job_key: j for j in db.execute(select(Job)).scalars()}
        assert rows["waiting"].next_trigger_at == now
        assert rows["idle"].next_trigger_at == now
        assert rows["manual"].next_trigger_at == past
        assert rows["running"].next_trigger_at == past
        assert rows["future"].next_trigger_at == future
        assert rows["disabled"].next_trigger_at == past

    def test_done_state_skips_the_work(self, memory_db, monkeypatch):
        from app.services.data_sync.maintenance import (
            JOB_KEY,
            MAINTENANCE_VERSION,
            _ticker_maintenance_sync,
            set_maintenance_value,
        )
        from app.services.indicators import INDICATOR_VERSION

        set_maintenance_value("version", str(MAINTENANCE_VERSION))
        set_maintenance_value("indicator_version", str(INDICATOR_VERSION))
        set_maintenance_value("state", "done")
        statuses = []
        monkeypatch.setattr(
            "app.jobs.runner.update_job_status_sync",
            lambda *a, **k: statuses.append((a, k)),
        )

        _ticker_maintenance_sync()

        args, kwargs = statuses[-1]
        assert args == (JOB_KEY, "idle")
        assert kwargs == {
            "progress": 100,
            "message": "Data maintenance not required",
        }

    def test_failed_after_attempt_cap_is_read_only(self, memory_db, monkeypatch):
        from app.services.data_sync.maintenance import (
            JOB_KEY,
            _ticker_maintenance_sync,
            set_maintenance_value,
        )

        set_maintenance_value("state", "failed")
        set_maintenance_value("attempts", "3")
        set_maintenance_value("notice", "Keep the last good data")
        statuses = []
        monkeypatch.setattr(
            "app.jobs.runner.update_job_status_sync",
            lambda *a, **k: statuses.append((a, k)),
        )

        _ticker_maintenance_sync()

        args, kwargs = statuses[-1]
        assert args == (JOB_KEY, "failed")
        assert kwargs["message"] == "Keep the last good data"

    def test_new_app_version_clears_failed_state(self, memory_db):
        from app.services.data_sync.maintenance import (
            get_maintenance_status,
            reset_for_new_app_version,
            set_maintenance_value,
        )

        set_maintenance_value("state", "failed")
        set_maintenance_value("attempts", "3")
        set_maintenance_value("stage", "4")

        assert reset_for_new_app_version("2026.12.4") is True
        status = get_maintenance_status()
        assert status["state"] == "pending"
        assert status["attempts"] == 0
        assert status["stage"] == 4
        assert reset_for_new_app_version("2026.12.4") is False

    def test_force_retry_clears_attempt_cap(self, memory_db):
        from app.services.data_sync.maintenance import (
            _consume_force_retry,
            get_maintenance_status,
            set_maintenance_value,
        )

        set_maintenance_value("state", "failed")
        set_maintenance_value("attempts", "3")
        set_maintenance_value("force_retry", "1")

        _consume_force_retry()

        status = get_maintenance_status()
        assert status["state"] == "pending"
        assert status["attempts"] == 0

    def test_rebuild_gate_raises_on_systemic_failure(self, memory_db, monkeypatch):
        from app.services import indicators as svc
        from app.services.data_sync import maintenance as m

        with memory_db.Session() as db:
            for i in range(11):
                db.add(_daily(f"SYM{i}", date(2026, 2, 2)))
            db.commit()

        def fail(symbol):
            raise RuntimeError("write failed")

        monkeypatch.setattr(svc, "prepare_daily_indicator_updates", fail)
        monkeypatch.setattr("app.jobs.runner.update_job_status_sync", lambda *a, **k: None)

        with pytest.raises(RuntimeError):
            m._full_indicator_rebuild(4)
        assert m.get_maintenance_value("indicator_version") is None

    def test_stage_failure_sets_pending_then_failed(self, memory_db, monkeypatch):
        from app.services.data_sync import gap_fill
        from app.services.data_sync.maintenance import (
            _ticker_maintenance_sync,
            get_maintenance_status,
            set_maintenance_value,
        )

        statuses = []
        monkeypatch.setattr(
            "app.jobs.runner.update_job_status_sync",
            lambda *a, **k: statuses.append(a),
        )
        monkeypatch.setattr(
            gap_fill,
            "find_daily_gap_dates",
            lambda: (_ for _ in ()).throw(RuntimeError("network down")),
        )

        set_maintenance_value("state", "pending")
        set_maintenance_value("stage", "0")
        set_maintenance_value("attempts", "2")
        _ticker_maintenance_sync()

        status = get_maintenance_status()
        assert status["state"] == "failed"
        assert status["attempts"] == 3
        assert "failed after three starts" in (status["notice"] or "")
        assert statuses[-1][1] == "failed"

    def test_resume_from_failed_stage(self, memory_db, monkeypatch):
        from app.services.data_sync.maintenance import (
            MAINTENANCE_VERSION,
            _ticker_maintenance_sync,
            get_maintenance_status,
            set_maintenance_value,
        )

        calls, _ = _stub_stages(monkeypatch)
        monkeypatch.setattr(
            "app.jobs.runner.update_job_status_sync", lambda *a, **k: None
        )
        set_maintenance_value("state", "pending")
        set_maintenance_value("stage", "3")
        set_maintenance_value("attempts", "1")
        set_maintenance_value("indicator_version", "2")

        _ticker_maintenance_sync()

        assert [name for name, _ in calls] == [
            "indicators", "scores", "ranges", "intraday", "filings", "news", "alerts",
        ]
        status = get_maintenance_status()
        assert status["state"] == "done"
        assert status["version"] == MAINTENANCE_VERSION
        assert status["stage"] == 9
        assert status["attempts"] == 0
        assert status["required"] is False

    def test_old_indicator_version_triggers_rebuild(self, memory_db, monkeypatch):
        from app.services.data_sync.maintenance import (
            _ticker_maintenance_sync,
            set_maintenance_value,
        )
        from app.services.indicators import INDICATOR_VERSION

        calls, _ = _stub_stages(monkeypatch)
        monkeypatch.setattr(
            "app.jobs.runner.update_job_status_sync", lambda *a, **k: None
        )
        set_maintenance_value("state", "pending")
        set_maintenance_value("stage", "0")
        set_maintenance_value("indicator_version", "1")

        _ticker_maintenance_sync()

        names = [name for name, _ in calls]
        assert names == [
            "gap_fill", "backfill", "indicators", "rebuild", "scores",
            "ranges", "intraday", "filings", "news", "alerts",
        ]
        from app.services.data_sync.maintenance import get_maintenance_value

        assert get_maintenance_value("indicator_version") == str(INDICATOR_VERSION)

    def test_history_repair_forces_rebuild(self, memory_db, monkeypatch):
        from app.services.data_sync import gap_fill
        from app.services.data_sync.maintenance import (
            _ticker_maintenance_sync,
            set_maintenance_value,
        )
        from app.services.indicators import INDICATOR_VERSION

        calls, _ = _stub_stages(monkeypatch)
        # A repaired gap means stage 1/2 can rewrite old closes.
        monkeypatch.setattr(
            gap_fill, "find_daily_gap_dates", lambda: [date(2026, 3, 2)]
        )
        monkeypatch.setattr(
            "app.jobs.runner.update_job_status_sync", lambda *a, **k: None
        )
        set_maintenance_value("state", "pending")
        set_maintenance_value("stage", "0")
        set_maintenance_value("indicator_version", str(INDICATOR_VERSION))

        _ticker_maintenance_sync()

        assert ("rebuild", 4) in calls

    def test_resume_past_rebuild_still_rebuilds_old_version(
        self, memory_db, monkeypatch
    ):
        from app.services.data_sync.maintenance import (
            _ticker_maintenance_sync,
            set_maintenance_value,
        )

        calls, _ = _stub_stages(monkeypatch)
        monkeypatch.setattr(
            "app.jobs.runner.update_job_status_sync", lambda *a, **k: None
        )
        set_maintenance_value("state", "pending")
        set_maintenance_value("stage", "5")
        set_maintenance_value("indicator_version", "1")

        _ticker_maintenance_sync()

        names = [name for name, _ in calls]
        assert ("rebuild", 4) in calls
        assert names.index("rebuild") < names.index("scores")

    def test_resume_after_history_repair_still_rebuilds(
        self, memory_db, monkeypatch
    ):
        from app.services.data_sync.maintenance import (
            INDICATOR_VERSION,
            _ticker_maintenance_sync,
            get_maintenance_value,
            set_maintenance_value,
        )

        calls, _ = _stub_stages(monkeypatch)
        monkeypatch.setattr(
            "app.jobs.runner.update_job_status_sync", lambda *a, **k: None
        )
        # A previous start repaired history in stage 1/2, then crashed.
        set_maintenance_value("state", "pending")
        set_maintenance_value("stage", "3")
        set_maintenance_value("history_repaired", "1")
        set_maintenance_value("indicator_version", str(INDICATOR_VERSION))

        _ticker_maintenance_sync()

        assert ("rebuild", 4) in calls
        assert get_maintenance_value("history_repaired") in (None, "")

    def test_guard_future_news(self, memory_db):
        from app.models.news import NewsArticle
        from app.services.data_sync.maintenance import guard_future_news

        now = datetime(2026, 6, 1, 12, 0)
        with memory_db.Session() as db:
            db.add_all([
                NewsArticle(
                    url="https://example.test/future",
                    source="test",
                    publish_date=now + timedelta(days=10),
                    fetched_at=now,
                ),
                NewsArticle(
                    url="https://example.test/near",
                    source="test",
                    publish_date=now + timedelta(hours=12),
                    fetched_at=now,
                ),
            ])
            db.commit()

        assert guard_future_news(now=now) == 1
        with memory_db.Session() as db:
            urls = set(db.execute(select(NewsArticle.url)).scalars())
        assert urls == {"https://example.test/near"}


# ---------------------------------------------------------------------------
# Data health and API contract
# ---------------------------------------------------------------------------


class TestDataHealth:
    def test_payload_reports_anchors_and_probes(self, memory_db):
        from app.models.news import NewsArticle
        from app.models.ticker import TickerScore
        from app.services.data_sync.health import WATCHLIST_PROBE, get_data_health

        latest = date(2026, 4, 10)
        now = datetime(2026, 4, 10, 18, 0)
        with memory_db.Session() as db:
            db.add(_daily("SIEMENS", latest, 2100.0))
            db.add(_daily("TCS", latest, 3900.0))
            db.flush()
            db.execute(
                text("UPDATE ticker_daily SET rsi_14 = 49.28 WHERE symbol = 'SIEMENS'")
            )
            db.execute(
                text("UPDATE ticker_daily SET rsi_14 = 60.67 WHERE symbol = 'TCS'")
            )
            db.add(
                TickerScore(
                    symbol="AAA",
                    compute_date=latest,
                    computed_at=now,
                    price_asof=latest,
                )
            )
            db.add(
                TickerScore(
                    symbol="BBB",
                    compute_date=latest,
                    computed_at=now,
                    price_asof=None,
                )
            )
            db.add(
                NewsArticle(
                    url="https://example.test/future",
                    source="test",
                    publish_date=datetime.now() + timedelta(days=10),
                    fetched_at=now,
                )
            )
            db.commit()

        payload = get_data_health()

        assert payload["as_of"] == str(latest)
        assert payload["scores"]["rows"] == 2
        assert payload["scores"]["missing_price_asof"] == 1
        assert payload["news"]["future_dated_rows"] == 1
        assert payload["maintenance"]["state"] == "pending"
        assert [row["symbol"] for row in payload["watchlist_rsi"]] == list(
            WATCHLIST_PROBE
        )
        rsi = {row["symbol"]: row["rsi_14"] for row in payload["watchlist_rsi"]}
        assert rsi["SIEMENS"] == 49.28
        assert rsi["TCS"] == 60.67
        assert rsi["BSE"] is None

    async def test_trigger_is_rejected_for_maintenance(self, memory_db):
        from fastapi import HTTPException
        import pytest
        from app.routers.jobs import trigger_job_endpoint

        class _Result:
            def scalar_one_or_none(self):
                return object()

        class _DB:
            async def execute(self, stmt):
                return _Result()

        with pytest.raises(HTTPException) as excinfo:
            await trigger_job_endpoint(
                "job.data_maintenance", force=False, db=_DB()
            )

        assert excinfo.value.status_code == 409
        assert "automatically" in excinfo.value.detail

    def test_health_route_is_registered(self):
        from app.routers.jobs import router

        paths = [route.path for route in router.routes]
        assert "/jobs/data-health" in paths
        assert "/jobs/data-maintenance" in paths
        # Static paths must be declared before the dynamic job_key route.
        assert paths.index("/jobs/data-health") < paths.index("/jobs/{job_key}")
        assert paths.index("/jobs/data-maintenance") < paths.index("/jobs/{job_key}")


# ---------------------------------------------------------------------------
# Pipeline order
# ---------------------------------------------------------------------------


class TestStartupPipelineOrder:
    def test_maintenance_runs_between_universe_and_backfill(self):
        source = (ROOT / "app" / "orchestrator.py").read_text(encoding="utf-8")
        universe = source.index('stage_name="stock_universe"')
        maintenance = source.index('stage_name="data_maintenance"')
        backfill = source.index('stage_name="ticker_backfill"')

        assert universe < maintenance < backfill
        assert "if mode == PipelineMode.STARTUP:" in source[universe:maintenance]
        assert source.count("skip_reason=maintenance_skip") == 3

    def test_backfill_resume_uses_last_symbol(self):
        from app.services.data_sync.backfill import _resume_index

        symbols = ["A", "B", "C"]
        assert _resume_index(symbols, None) == 0
        assert _resume_index(symbols, "B") == 2
        assert _resume_index(symbols, "C") == 3
        assert _resume_index(symbols, "GONE") == 0


# ---------------------------------------------------------------------------
# Backfill plan (deep repair selection)
# ---------------------------------------------------------------------------


class TestBackfillPlan:
    """Deep repair is selected for history that was never fetched.

    A thin symbol whose stored rows already span more than a year has been
    fetched before. It gets the incremental path, and internal gaps are
    repaired by the gap detector. A thin symbol whose history starts inside
    the last year is marked deep and converges after one full fetch.
    """

    def _seed(self, db):
        from app.models.stockuniverse import StockUniverse

        today = date.today()
        with db.Session() as session:
            for sym in ("AAA", "BBB", "CCC"):
                session.add(
                    StockUniverse(
                        symbol=sym,
                        company_name=sym,
                        segment="EQ",
                        industry="Test",
                        ticker_failure_count=0,
                        review_status=None,
                    )
                )
            # AAA: 120 consecutive rows ending today -> short history span.
            for i in range(120):
                session.add(_daily("AAA", today - timedelta(days=119 - i)))
            # BBB: 120 rows spanning 400 days, last row 280 days old -> stale
            # but the stored history is old, so it was fetched before.
            for i in range(120):
                session.add(_daily("BBB", today - timedelta(days=399 - i)))
            # CCC: 250 rows ending today -> complete.
            for i in range(250):
                session.add(_daily("CCC", today - timedelta(days=249 - i)))
            session.commit()

    def test_deep_only_for_short_history_span(self, memory_db, monkeypatch):
        import app.services.ticker_warehouse as tw

        monkeypatch.setattr(tw, "_get_session", memory_db.Session)
        monkeypatch.setattr(tw, "get_last_trading_day", lambda: date.today())
        self._seed(memory_db)

        plan = dict(tw.get_backfill_plan())

        assert plan["AAA"] is True
        assert plan["BBB"] is False
        assert "CCC" not in plan
        assert tw.get_symbols_needing_backfill() == [s for s, _ in tw.get_backfill_plan()]


# ---------------------------------------------------------------------------
# PR review follow-ups
# ---------------------------------------------------------------------------


class TestReviewFollowups:
    def test_revised_candle_rewrites_later_indicators(self, memory_db):
        from app.services import indicators as svc

        sessions = _sessions(70)
        stamp = datetime(2026, 6, 1, 12, 0)
        with memory_db.Session() as db:
            for i, day in enumerate(sessions):
                db.add(
                    _daily("AAA", day, 100.0 + i, indicators_updated_at=stamp)
                )
            # A prepended candle shifts every later indicator value. The
            # upsert clears the stamp on the affected row.
            db.add(_daily("AAA", sessions[0] - timedelta(days=1), 90.0))
            db.commit()

        updates = svc.prepare_pending_daily_indicator_updates("AAA")

        assert len(updates) == 71

    def test_indicator_only_bump_triggers_run(self, memory_db, monkeypatch):
        from app.services.indicators import INDICATOR_VERSION

        calls, maintenance = _stub_stages(monkeypatch)
        maintenance.set_maintenance_value("version", "1")
        maintenance.set_maintenance_value("state", "done")
        maintenance.set_maintenance_value("indicator_version", "1")

        assert maintenance.get_maintenance_status()["required"] is True

        maintenance._ticker_maintenance_sync()

        assert any(name == "rebuild" for name, _ in calls)

    def test_rebuild_failure_does_not_advance_checkpoint(self, memory_db, monkeypatch):
        from app.services import indicators as svc
        from app.services.data_sync import maintenance

        for symbol in ("AAA", "BBB", "CCC"):
            for day in _sessions(3):
                with memory_db.Session() as db:
                    db.add(_daily(symbol, day))
                    db.commit()

        def prepare(symbol):
            if symbol == "AAA":
                raise RuntimeError("boom")
            return []

        monkeypatch.setattr(svc, "prepare_daily_indicator_updates", prepare)
        monkeypatch.setattr(svc, "flush_daily_indicator_updates", lambda updates: 0)
        monkeypatch.setattr("app.jobs.runner.update_job_status_sync", lambda *a, **k: None)

        maintenance._full_indicator_rebuild(4)

        # The failed symbol is the first one, so no later symbol may become
        # the resume checkpoint.
        assert maintenance.get_stage_item(4) in (None, "")

    def test_shutdown_leaves_state_pending(self, memory_db, monkeypatch):
        calls, maintenance = _stub_stages(monkeypatch)
        maintenance.set_maintenance_value("indicator_version", "2")
        monkeypatch.setattr(maintenance, "_shutdown_requested", lambda: True)

        maintenance._ticker_maintenance_sync()

        assert maintenance.get_maintenance_value("state") == "pending"

    def test_filings_resume_checkpoint_is_used(self, memory_db, monkeypatch):
        calls, maintenance = _stub_stages(monkeypatch)
        # Resume in the middle of stage 8: the checkpoint must survive and be
        # passed to the first fetch.
        maintenance.set_maintenance_value("state", "pending")
        maintenance.set_maintenance_value("stage", "8")
        maintenance.set_stage_item(8, "AAA")
        resumes: list = []
        responses = [(3, "BBB"), (0, None)]

        def filings(resume_after=None):
            resumes.append(resume_after)
            return responses.pop(0)

        monkeypatch.setattr(maintenance, "sync_watchlist_filings", filings)

        maintenance._ticker_maintenance_sync()

        assert resumes == ["AAA", "BBB"]

    def test_migration_downgrade_is_idempotent(self, tmp_path, monkeypatch):
        import importlib.util
        from pathlib import Path as _Path

        import sqlalchemy as sa
        from alembic.migration import MigrationContext
        from alembic.operations import Operations

        path = (
            _Path(__file__).resolve().parents[1]
            / "alembic"
            / "versions"
            / "a22222222222a_add_score_price_anchor.py"
        )
        spec = importlib.util.spec_from_file_location("mig_a22222222222a", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        engine = sa.create_engine(f"sqlite:///{tmp_path / 'mig.db'}")
        with engine.begin() as conn:
            conn.execute(
                sa.text(
                    "CREATE TABLE ticker_scores "
                    "(id INTEGER PRIMARY KEY, price_asof DATE, frame_rows INTEGER)"
                )
            )
        with engine.connect() as conn:
            monkeypatch.setattr(
                mod, "op", Operations(MigrationContext.configure(conn))
            )
            mod.downgrade()
            mod.downgrade()  # a second downgrade must not fail
            mod.upgrade()  # and the columns are restored
            conn.commit()

        columns = {c["name"] for c in sa.inspect(engine).get_columns("ticker_scores")}
        assert {"price_asof", "frame_rows"} <= columns


class TestSecondReviewRound:
    def test_stage4_ignores_the_stage2_checkpoint(self, memory_db, monkeypatch):
        from app.services import indicators as svc
        from app.services.data_sync import maintenance

        seen: list[str] = []
        for symbol in ("AAA", "BBB", "CCC", "DDD"):
            with memory_db.Session() as db:
                db.add(_daily(symbol, date(2026, 3, 2)))
                db.commit()

        monkeypatch.setattr(
            svc, "prepare_daily_indicator_updates", lambda s: seen.append(s) or []
        )
        monkeypatch.setattr(svc, "flush_daily_indicator_updates", lambda u: 0)
        monkeypatch.setattr("app.jobs.runner.update_job_status_sync", lambda *a, **k: None)
        # Stage 2 left its own checkpoint behind.
        maintenance.set_stage_item(2, "CCC")
        maintenance.set_maintenance_value("stage", "4")

        maintenance._full_indicator_rebuild(4)

        # Every symbol is rebuilt; stage 2's symbol must not skip AAA-C.
        assert seen == ["AAA", "BBB", "CCC", "DDD"]

    def test_remaining_gaps_leave_the_run_pending(self, memory_db, monkeypatch):
        from app.services.data_sync import gap_fill, maintenance

        calls, _ = _stub_stages(monkeypatch)
        monkeypatch.setattr(gap_fill, "find_daily_gap_dates", lambda: [date(2026, 3, 2)])
        monkeypatch.setattr(gap_fill, "_ticker_daily_gap_fill_sync", lambda: 3)
        maintenance.set_maintenance_value("indicator_version", "2")

        maintenance._ticker_maintenance_sync()

        assert maintenance.get_maintenance_value("state") == "pending"
        # A run with known gaps must not stamp the version.
        assert maintenance.get_maintenance_value("version") in (None, "")
        assert not any(name == "scores" for name, _ in calls)

    def test_backfill_uses_the_full_window_for_short_history(self, monkeypatch):
        from app.services import ticker_warehouse as tw

        captured: list = []
        monkeypatch.setattr(tw, "_symbol_last_date", lambda s: date(2026, 12, 11))
        monkeypatch.setattr(tw, "_symbol_first_date", lambda s: date(2026, 11, 1))
        monkeypatch.setattr(
            tw, "_backfill_symbol_charting",
            lambda symbol, days, from_date=None: captured.append((days, from_date)) or 0,
        )
        monkeypatch.setattr(
            tw, "_backfill_symbol_equity_history", lambda symbol, days: 0
        )

        # 40 stored days cannot serve a 400-day portfolio request.
        tw.backfill_symbol("AAA", days=400)
        assert captured[-1] == (400, None)

        # A long stored span keeps the cheap incremental fetch.
        monkeypatch.setattr(tw, "_symbol_first_date", lambda s: date(2024, 1, 1))
        tw.backfill_symbol("AAA", days=400)
        days, from_date = captured[-1]
        assert from_date == date(2026, 12, 9)

    def test_empty_table_stamps_the_indicator_version(self, memory_db):
        from app.services.data_sync import maintenance
        from app.services.indicators import INDICATOR_VERSION

        maintenance._full_indicator_rebuild(4)

        assert (
            maintenance.get_maintenance_value("indicator_version")
            == str(INDICATOR_VERSION)
        )
        assert maintenance.get_maintenance_status()["required"] is (
            maintenance.get_maintenance_status()["version"] < maintenance.MAINTENANCE_VERSION
        )

    def test_bhavcopy_empty_body_is_not_a_holiday(self, monkeypatch):
        import pandas as pd
        import pytest
        from app.services import ticker_warehouse as tw

        monkeypatch.setattr("nsepython.get_bhavcopy", lambda day: pd.DataFrame())

        with pytest.raises(tw.BhavcopyUnavailable):
            tw.bulk_update_via_bhavcopy("01-01-2026", strict=True)

        # Non-strict callers keep the old zero return.
        assert tw.bulk_update_via_bhavcopy("01-01-2026") == 0

    async def test_stage_failure_status_policy(self, monkeypatch):
        import app.jobs.runner as runner
        import app.backgroundtasks._runtime as runtime
        from app.orchestrator import Orchestrator, PipelineMode

        statuses: list[tuple[str, str]] = []

        async def fake_update(job_key, status, **kwargs):
            statuses.append((job_key, status))

        class _Event:
            def is_set(self):
                return False

        monkeypatch.setattr(runner, "update_job_status", fake_update)
        monkeypatch.setattr(runtime, "_is_job_enabled", lambda key: True)
        monkeypatch.setattr(runtime, "_shutdown_event", _Event())

        def boom():
            raise RuntimeError("network down")

        orch = Orchestrator()

        await orch._run_stage(
            PipelineMode.STARTUP,
            "ticker_daily_update",
            [("job.ticker_daily_update", boom, False)],
            progress_start=0,
            progress_end=10,
            stage_label="2a/8",
        )
        # A stage that can use cached data stays idle.
        assert ("job.ticker_daily_update", "idle") in statuses

        statuses.clear()
        await orch._run_stage(
            PipelineMode.STARTUP,
            "ticker_backfill",
            [("job.ticker_backfill", boom, False)],
            progress_start=0,
            progress_end=10,
            stage_label="2b/8",
        )
        # Missing history is a real failure.
        assert ("job.ticker_backfill", "failed") in statuses


# ---------------------------------------------------------------------------
# 52-week ranges
# ---------------------------------------------------------------------------


class TestRecompute52WeekRanges:
    def test_writes_dates_from_the_window(self, memory_db):
        """A text() query returns the DATE as TEXT; the writer must parse it."""
        from app.models.stockuniverse import StockUniverse
        from app.services.data_sync.maintenance import recompute_52w_ranges

        days = _sessions(5)
        with memory_db.Session() as db:
            db.add(
                StockUniverse(
                    symbol="AAA",
                    company_name="A",
                    segment="EQ",
                    industry="X",
                    ticker_failure_count=0,
                )
            )
            for index, day in enumerate(days):
                db.add(_daily("AAA", day, 100.0 + index))
            # A BE row with an extreme range must not enter the window.
            db.add(_daily("AAA", days[2], 500.0, series="BE"))
            db.commit()

        assert recompute_52w_ranges() == 1

        with memory_db.Session() as db:
            row = db.execute(
                select(StockUniverse).where(StockUniverse.symbol == "AAA")
            ).scalar_one()
            assert row.high_52w == pytest.approx(105.0)
            assert row.low_52w == pytest.approx(99.0)
            assert row.high_52w_date == datetime.combine(days[4], time.min)
            assert row.low_52w_date == datetime.combine(days[0], time.min)
            assert row.high_52w_updated_at is not None


# ---------------------------------------------------------------------------
# Pending indicator sweep at startup
# ---------------------------------------------------------------------------


class TestPendingIndicatorSweep:
    def test_has_pending_indicators_detects_null_rows(self, memory_db):
        from app.services.data_sync.maintenance import has_pending_indicators

        days = _sessions(2)
        stamp = datetime(2026, 1, 5, 18, 0)
        with memory_db.Session() as db:
            db.add(_daily("AAA", days[0], indicators_updated_at=stamp))
            db.add(_daily("AAA", days[1]))
            db.commit()

        assert has_pending_indicators() is True

        with memory_db.Session() as db:
            db.execute(
                text(
                    "UPDATE ticker_daily "
                    "SET indicators_updated_at = CURRENT_TIMESTAMP"
                )
            )
            db.commit()

        assert has_pending_indicators() is False

    def test_sweep_pending_indicators_clears_backlog(self, memory_db, monkeypatch):
        from app.services.data_sync import indicators as ds_indicators
        from app.services.data_sync import maintenance

        with memory_db.Session() as db:
            for i, day in enumerate(_sessions(70)):
                db.add(_daily("AAA", day, 100.0 + i))
            db.commit()

        def recorder(*, job_key, notify=True):
            assert job_key == "job.ticker_indicators"
            assert notify is True
            with memory_db.Session() as db:
                pending = db.execute(
                    text(
                        "SELECT 1 FROM ticker_daily "
                        "WHERE indicators_updated_at IS NULL LIMIT 1"
                    )
                ).first()
                db.execute(
                    text(
                        "UPDATE ticker_daily "
                        "SET indicators_updated_at = CURRENT_TIMESTAMP"
                    )
                )
                db.commit()
            if not pending:
                return {}
            return {"success": 1, "elapsed_s": 0.0, "rows_written": 70}

        monkeypatch.setattr(ds_indicators, "_run_indicator_sweep", recorder)

        assert maintenance.sweep_pending_indicators() == 1
        assert maintenance.sweep_pending_indicators() == 0

    def test_maintenance_version_two_requires_one_run(self, memory_db):
        from app.services.data_sync.maintenance import (
            get_maintenance_status,
            set_maintenance_value,
        )
        from app.services.indicators import INDICATOR_VERSION

        # The indicator generation is current, so only the repair-set
        # version decides.
        set_maintenance_value("indicator_version", str(INDICATOR_VERSION))
        set_maintenance_value("version", "1")
        assert get_maintenance_status()["required"] is True

        set_maintenance_value("version", "2")
        assert get_maintenance_status()["required"] is False

    def test_stage_1b_calls_the_pending_sweep(self):
        source = (ROOT / "app" / "orchestrator.py").read_text(encoding="utf-8")
        # Deleting the else branch also deletes this marker.
        sweep = source.index("None, sweep_pending_indicators")
        guard = source.index("if need_maintenance:", 0, sweep)
        indent = guard - (source.rfind("\n", 0, guard) + 1)

        # The sweep must sit in the else branch: when maintenance is not
        # needed, a restart can still leave a pending backlog. A sweep moved
        # into the if branch would come before the outer else.
        assert "\n" + " " * indent + "else:" in source[guard:sweep]
        assert "_run_indicator_sweep" not in source

    def test_sweep_runs_even_with_only_stale_stamps(self, memory_db, monkeypatch):
        from app.services.data_sync import indicators as ds_indicators
        from app.services.data_sync import maintenance

        # A stale-only backlog: the stamp exists, but it is older than the
        # row date. The null-only gate cannot see it.
        day = date(2026, 3, 2)
        with memory_db.Session() as db:
            db.add(
                _daily(
                    "AAA",
                    day,
                    indicators_updated_at=datetime.combine(
                        day - timedelta(days=1), time(18, 0)
                    ),
                )
            )
            db.commit()

        calls: list[dict] = []

        def recorder(**kwargs):
            calls.append(kwargs)
            return {"success": 2}

        def _no_gate_query():
            raise AssertionError("the sweep must not run a gate query")

        monkeypatch.setattr(ds_indicators, "_run_indicator_sweep", recorder)
        monkeypatch.setattr(maintenance, "_SyncSessionLocal", _no_gate_query)

        assert maintenance.sweep_pending_indicators() == 2
        assert calls == [{"job_key": "job.ticker_indicators", "notify": True}]

    def test_sweep_returns_zero_when_clean(self, monkeypatch):
        from app.services.data_sync import indicators as ds_indicators
        from app.services.data_sync import maintenance

        monkeypatch.setattr(ds_indicators, "_run_indicator_sweep", lambda **_: {})

        assert maintenance.sweep_pending_indicators() == 0

    def test_sweep_returns_minus_one_when_the_sweep_raises(self, monkeypatch):
        from app.services.data_sync import indicators as ds_indicators
        from app.services.data_sync import maintenance

        def fail(**_):
            raise RuntimeError("boom")

        monkeypatch.setattr(ds_indicators, "_run_indicator_sweep", fail)

        assert maintenance.sweep_pending_indicators() == -1
