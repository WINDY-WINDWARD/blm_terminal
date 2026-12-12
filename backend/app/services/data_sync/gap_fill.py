"""Bulk daily gap fill and internal-gap detection.

The startup backfill must repair a multi-session gap without fetching a
year of history for every symbol. One bhavcopy file covers the whole
market for one session, so a missing session costs one request and about
two thousand rows. The per-symbol charting path then handles only the
residual symbols.

This module bypasses the nightly weekend and market-hours guards. It is
a recovery path, not the nightly path. It keeps the single-writer rule:
dates are processed one at a time, in ascending order, and each date is
committed before the next request starts.

Public functions:
- ``find_daily_gap_dates()`` — sessions with too few stored rows.
- ``find_internal_gap_symbols()`` — symbols with holes inside their
  stored range.
- ``_ticker_daily_gap_fill_sync()`` — fill the dates, with a checkpoint
  per date.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from typing import Optional

from sqlalchemy import func, select

from app.database import _SyncSessionLocal
from app.models.ticker import TickerDaily

logger = logging.getLogger(__name__)

CHECKPOINT_TASK = "ticker_bhavcopy_gap_fill"
JOB_KEY = "job.ticker_bhavcopy_gap_fill"
EMPTY_DATES_KEY = "bhavcopy.empty_dates"

# A valid bhavcopy file holds the whole EQ market. A date with fewer rows
# than this is either missing or partial.
BHAVCOPY_MIN_ROWS = 2000

# Bound the work and the lookup window.
MAX_GAP_DATES = 10
PARTIAL_LOOKBACK_DAYS = 60
KEEP_EMPTY_DATES = 30

# NSE publishes the bhavcopy after the market closes. Today's file is not
# requested before this hour (IST is the server's local time).
MARKET_CLOSE_HOUR = 18


def recent_weekdays(count: int, end: Optional[date] = None) -> list[date]:
    """Return ``count`` weekdays, newest first.

    Public holidays are not modelled. A holiday simply has no bhavcopy
    file, so the fill skips it.
    """
    if count <= 0:
        return []
    cursor = end or date.today()
    days: list[date] = []
    while len(days) < count:
        if cursor.weekday() < 5:
            days.append(cursor)
        cursor -= timedelta(days=1)
    return days


def _bhavcopy_ready(day: date, now: Optional[datetime] = None) -> bool:
    """Return True when a bhavcopy file can exist for ``day``."""
    now = now or datetime.now()
    return day < now.date() or now.hour >= MARKET_CLOSE_HOUR


def _load_empty_dates() -> set[date]:
    """Return dates whose bhavcopy file was empty (holidays)."""
    from app.models.system_config import SystemConfig

    try:
        with _SyncSessionLocal() as db:
            raw = db.execute(
                select(SystemConfig.value).where(SystemConfig.key == EMPTY_DATES_KEY)
            ).scalar_one_or_none()
    except Exception as exc:
        logger.warning("gap_fill: read %s failed: %s", EMPTY_DATES_KEY, exc)
        return set()
    if not raw:
        return set()
    empty: set[date] = set()
    for part in raw.split(","):
        try:
            empty.add(date.fromisoformat(part.strip()))
        except ValueError:
            continue
    return empty


def _record_empty_date(target: date) -> None:
    """Keep the last empty bhavcopy dates so holidays cost one request."""
    from sqlalchemy.dialects.sqlite import insert as sqlite_insert

    from app.models.system_config import SystemConfig

    empty = sorted(_load_empty_dates() | {target})[-KEEP_EMPTY_DATES:]
    value = ",".join(d.isoformat() for d in empty)
    try:
        with _SyncSessionLocal() as db:
            stmt = sqlite_insert(SystemConfig).values(
                key=EMPTY_DATES_KEY, value=value, updated_at=datetime.now()
            )
            stmt = stmt.on_conflict_do_update(
                index_elements=["key"],
                set_={"value": value, "updated_at": datetime.now()},
            )
            db.execute(stmt)
            db.commit()
    except Exception as exc:
        logger.warning("gap_fill: write %s failed: %s", EMPTY_DATES_KEY, exc)


def find_daily_gap_dates(
    lookback: int = MAX_GAP_DATES, min_rows: int = BHAVCOPY_MIN_ROWS
) -> list[date]:
    """Return sessions that need a bhavcopy fill, oldest first.

    Every ready weekday in the last ``PARTIAL_LOOKBACK_DAYS`` days is
    compared with the stored row count. A date is selected when fewer than
    ``min_rows`` rows are stored, so a completely missing session (zero
    rows) is selected like a partial one. Dates before the first stored
    session are not gaps, because the history may simply start later.
    Known empty (holiday) files and today's unpublished file are skipped.
    At most ``lookback`` dates are returned, oldest first, so the window
    advances run by run.
    """
    today = date.today()
    window_start = today - timedelta(days=PARTIAL_LOOKBACK_DAYS)
    with _SyncSessionLocal() as db:
        first_date = db.execute(select(func.min(TickerDaily.date))).scalar()
        rows = db.execute(
            select(TickerDaily.date, func.count(TickerDaily.symbol))
            .where(TickerDaily.date >= window_start)
            .group_by(TickerDaily.date)
        ).all()
    counts = {d: int(n) for d, n in rows}
    empty = _load_empty_dates()

    covered_start = window_start
    if first_date is not None and first_date > window_start:
        covered_start = first_date

    candidates = [
        day
        for day in recent_weekdays(PARTIAL_LOOKBACK_DAYS, end=today)
        if day >= covered_start
        and day.weekday() < 5
        and day not in empty
        and _bhavcopy_ready(day)
        and counts.get(day, 0) < min_rows
    ]
    return sorted(candidates)[:lookback]


def find_internal_gap_symbols(
    lookback_sessions: int = 60, max_symbols: int = 100
) -> list[str]:
    """Return symbols with holes inside their stored date range.

    The trading calendar is built from the stored daily rows, so public
    holidays are not expected. A symbol is flagged when it has fewer
    sessions than the calendar between its own first and last stored
    date inside the window.
    """
    from app.services.data_sync.score_integrity import load_trading_calendar

    calendar = load_trading_calendar()
    if not calendar:
        return []
    window = calendar[-lookback_sessions:] if lookback_sessions > 0 else calendar
    if not window:
        return []
    oldest = window[0]
    expected_by_date = {d: i for i, d in enumerate(window)}

    with _SyncSessionLocal() as db:
        rows = db.execute(
            select(
                TickerDaily.symbol,
                func.count(func.distinct(TickerDaily.date)),
                func.min(TickerDaily.date),
                func.max(TickerDaily.date),
            )
            .where(
                TickerDaily.date >= oldest,
                TickerDaily.close.isnot(None),
                TickerDaily.close > 0,
            )
            .group_by(TickerDaily.symbol)
        ).all()

    flagged: list[str] = []
    for symbol, count, first, last in rows:
        if first not in expected_by_date or last not in expected_by_date:
            continue
        expected = expected_by_date[last] - expected_by_date[first] + 1
        if int(count) < expected:
            flagged.append(symbol)
            if len(flagged) >= max_symbols:
                break
    return flagged


def _ticker_daily_gap_fill_sync() -> int:
    """Fill missing daily sessions from bhavcopy, one date at a time.

    Returns the number of gap dates that still need a fill. Zero means the
    window is closed. A non-zero value means the app stopped or a fetch
    failed, so the caller must leave the run pending and try again later.
    """
    from app.jobs.runner import update_job_status_sync
    from app.services.checkpoint_service import (
        clear_checkpoint,
        get_checkpoint,
        set_checkpoint,
    )

    try:
        from app.backgroundtasks._runtime import _shutdown_event

        def _stopped() -> bool:
            return _shutdown_event.is_set()

    except Exception:  # pragma: no cover - runtime always provides the event
        def _stopped() -> bool:
            return False

    from app.services import ticker_warehouse

    gaps = find_daily_gap_dates()
    if not gaps:
        clear_checkpoint(CHECKPOINT_TASK)
        update_job_status_sync(JOB_KEY, "idle", progress=100, message="No daily gaps")
        return 0

    last_done, cursor_info = get_checkpoint(CHECKPOINT_TASK)
    resume_after: Optional[date] = None
    if cursor_info:
        try:
            resume_after = date.fromisoformat(cursor_info)
        except ValueError:
            resume_after = None

    pending = [d for d in gaps if resume_after is None or d > resume_after]
    total = len(gaps)
    completed = total - len(pending)
    written = 0
    handled: set[date] = set()

    def _remaining() -> int:
        """Dates from this window that still need a fill."""
        return len([d for d in pending if d not in handled])

    logger.info(
        "ticker_daily_gap_fill: %d gap date(s), %d pending after checkpoint %s",
        total,
        len(pending),
        resume_after,
    )

    for target in pending:
        if _stopped():
            update_job_status_sync(
                JOB_KEY,
                "paused",
                progress=int(completed / total * 100),
                message=f"Gap fill paused after {target.isoformat()}",
            )
            return _remaining()

        date_str = target.strftime("%d-%m-%Y")
        update_job_status_sync(
            JOB_KEY,
            "running",
            progress=int(completed / total * 100),
            message=f"Filling daily gap {date_str} ({completed + 1}/{total})",
        )
        rows = None
        for attempt in (1, 2):
            try:
                rows = ticker_warehouse.bulk_update_via_bhavcopy(date_str, strict=True)
                break
            except Exception as exc:
                if "404" in str(exc):
                    # No file for this date means a holiday, not a failure.
                    rows = 0
                    break
                logger.warning(
                    "ticker_daily_gap_fill: %s attempt %d failed: %s",
                    date_str,
                    attempt,
                    exc,
                )
                rows = None

        if rows is None:
            # Do not move the checkpoint past a date that was never filled.
            update_job_status_sync(
                JOB_KEY,
                "paused",
                progress=int(completed / total * 100),
                message=f"Gap fill paused at {date_str}: fetch failed",
            )
            return _remaining()
        if rows:
            written += rows
            logger.info("ticker_daily_gap_fill: %s wrote %d rows", date_str, rows)
        else:
            _record_empty_date(target)
            logger.info(
                "ticker_daily_gap_fill: %s returned 0 rows (holiday or missing file)",
                date_str,
            )

        completed += 1
        handled.add(target)
        set_checkpoint(CHECKPOINT_TASK, last_symbol=target.isoformat(), cursor_info=target.isoformat())

    clear_checkpoint(CHECKPOINT_TASK)
    update_job_status_sync(
        JOB_KEY,
        "idle",
        progress=100,
        message=f"Daily gap fill complete ({written} rows)",
    )
    return 0
