"""Automatic post-update data maintenance.

The installer replaces files only. The first backend start after an
update detects a version change and runs this maintenance pipeline on
its own. No user action is needed at any point.

State lives in ``system_config``:

- ``maintenance.version``  — repair set already applied.
- ``maintenance.state``    — ``pending``, ``running``, ``done``, ``failed``.
- ``maintenance.stage``    — current stage number (1-9).
- ``maintenance.item``     — resume checkpoint inside the stage.
- ``maintenance.attempts`` — failed starts since the last success.
- ``maintenance.message``  — current progress text.
- ``maintenance.notice``   — read-only notice for the UI.
- ``indicator.version``    — indicator formula generation.

Every stage uses the same single writer and runs alone. Each stage
commits its data before it moves its checkpoint. A crash loses at most
one symbol or one batch. A failed stage retries on the next start. After
``MAX_ATTEMPTS`` failed starts the state becomes ``failed`` and the app
shows a read-only notice. The next successful start resets the counter.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.database import _SyncSessionLocal
from app.models.corporatefilings import CorporateFiling
from app.models.job import Job
from app.models.news import NewsArticle
from app.models.stockuniverse import StockUniverse
from app.models.system_config import SystemConfig
from app.models.ticker import TickerDaily
from app.services.indicators import INDICATOR_VERSION

logger = logging.getLogger(__name__)

MAINTENANCE_VERSION = 2  # 2: sweep pending indicators at startup after a restart
MAX_ATTEMPTS = 3

JOB_KEY = "job.data_maintenance"

APP_VERSION_KEY = "maintenance.app_version"
FORCE_RETRY_KEY = "maintenance.force_retry"

STATE_KEYS = {
    "version": "maintenance.version",
    "state": "maintenance.state",
    "stage": "maintenance.stage",
    "item": "maintenance.item",
    "attempts": "maintenance.attempts",
    "message": "maintenance.message",
    "notice": "maintenance.notice",
    "indicator_version": "indicator.version",
    "gap_sessions": "maintenance.gap_sessions",
    "app_version": "maintenance.app_version",
    "force_retry": "maintenance.force_retry",
    "history_repaired": "maintenance.history_repaired",
    "rebuild_failures": "maintenance.rebuild_failures",
}

# Stage boundaries as (start, end) percent of the job progress bar.
_STAGE_PROGRESS = {
    1: (0, 10),
    2: (10, 30),
    3: (30, 40),
    4: (40, 60),
    5: (60, 75),
    6: (75, 80),
    7: (80, 92),
    8: (92, 97),
    9: (97, 100),
}


# ---------------------------------------------------------------------------
# State helpers
# ---------------------------------------------------------------------------

def get_maintenance_value(key: str) -> Optional[str]:
    """Read one ``system_config`` value by short name or full key."""
    full_key = STATE_KEYS.get(key, key)
    try:
        with _SyncSessionLocal() as db:
            row = db.execute(
                select(SystemConfig.value).where(SystemConfig.key == full_key)
            ).scalar_one_or_none()
            return row
    except Exception as exc:
        logger.warning("maintenance: read %s failed: %s", full_key, exc)
        return None


def set_maintenance_value(key: str, value: Optional[str]) -> None:
    """Upsert one ``system_config`` value by short name or full key."""
    full_key = STATE_KEYS.get(key, key)
    try:
        with _SyncSessionLocal() as db:
            stmt = sqlite_insert(SystemConfig).values(
                key=full_key, value=value, updated_at=datetime.now()
            )
            stmt = stmt.on_conflict_do_update(
                index_elements=["key"],
                set_={"value": value, "updated_at": datetime.now()},
            )
            db.execute(stmt)
            db.commit()
    except Exception as exc:
        logger.warning("maintenance: write %s failed: %s", full_key, exc)


def _int_value(key: str, default: int = 0) -> int:
    raw = get_maintenance_value(key)
    try:
        return int(raw) if raw is not None else default
    except (TypeError, ValueError):
        return default


def get_maintenance_status() -> dict:
    """Return the current maintenance state for the API and the UI."""
    stage = _int_value("stage")
    return {
        "version": _int_value("version"),
        "current_version": MAINTENANCE_VERSION,
        # An indicator formula bump alone must start maintenance too.
        "required": (
            _int_value("version") < MAINTENANCE_VERSION
            or _int_value("indicator_version") < INDICATOR_VERSION
        ),
        "state": get_maintenance_value("state") or "pending",
        "stage": stage,
        "item": get_stage_item(stage) if stage else None,
        "attempts": _int_value("attempts"),
        "message": get_maintenance_value("message"),
        "notice": get_maintenance_value("notice"),
        "indicator_version": _int_value("indicator_version"),
        "current_indicator_version": INDICATOR_VERSION,
    }


def _progress_text(stage: int, text: str) -> None:
    from app.jobs.runner import update_job_status_sync

    start, end = _STAGE_PROGRESS.get(stage, (0, 100))
    update_job_status_sync(
        JOB_KEY, "running", progress=start, message=f"Stage {stage}/9: {text}"[:128]
    )
    set_maintenance_value("message", f"Stage {stage}/9: {text}")


def _stage_item_key(stage: int) -> str:
    """Checkpoint key for one stage.

    Every stage keeps its own symbol checkpoint. Stage 2 and stage 4 both
    walk symbols, so a shared key would let one stage skip the other's work.
    """
    return f"maintenance.item.{stage}"


def get_stage_item(stage: int) -> Optional[str]:
    return get_maintenance_value(_stage_item_key(stage))


def set_stage_item(stage: int, value: Optional[str]) -> None:
    set_maintenance_value(_stage_item_key(stage), value)


def _enter_stage(stage: int) -> None:
    set_maintenance_value("stage", str(stage))


def _stage_already_done(current_stage: int, stage: int) -> bool:
    return current_stage > stage


def _shutdown_requested() -> bool:
    """True when the app is stopping, so the run can resume next start."""
    try:
        from app.backgroundtasks._runtime import _shutdown_event

        return _shutdown_event.is_set()
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Standalone recovery steps
# ---------------------------------------------------------------------------

def reset_overdue_triggers(now: Optional[datetime] = None) -> int:
    """Clear stuck cron triggers so jobs resume on the next start.

    Historical runs are never replayed. Only the trigger time is moved to
    now. The scheduler then runs one fresh cycle per job.
    """
    now = now or datetime.now()
    try:
        with _SyncSessionLocal() as db:
            result = db.execute(
                update(Job)
                .where(
                    Job.is_enabled.is_(True),
                    Job.is_manual_only.is_(False),
                    Job.next_trigger_at.isnot(None),
                    Job.next_trigger_at < now,
                    Job.status.in_(("waiting", "idle")),
                )
                .values(next_trigger_at=now)
            )
            db.commit()
            count = int(result.rowcount or 0)
    except Exception as exc:
        logger.warning("reset_overdue_triggers: %s", exc)
        return 0
    if count:
        logger.info("reset_overdue_triggers: moved %d overdue trigger(s) to now", count)
    return count


def reset_for_new_app_version(version: Optional[str] = None) -> bool:
    """Allow three fresh attempts after an app update.

    A ``failed`` state stops the automatic retry. An update is the
    approved retry point: the first start of a new version clears the
    failure once and keeps the stage checkpoint.
    """
    from app.config import settings

    version = version or settings.blm_app_version
    if get_maintenance_value(APP_VERSION_KEY) == version:
        return False
    set_maintenance_value(APP_VERSION_KEY, version)
    if get_maintenance_value("state") not in ("failed", "pending", "running"):
        return False
    set_maintenance_value("state", "pending")
    set_maintenance_value("attempts", "0")
    set_maintenance_value("notice", "")
    logger.info("maintenance: new app version %s, automatic retry enabled", version)
    return True


def _consume_force_retry() -> None:
    """Support escape hatch: one retry after the attempt cap."""
    if get_maintenance_value(FORCE_RETRY_KEY) != "1":
        return
    set_maintenance_value(FORCE_RETRY_KEY, "0")
    set_maintenance_value("state", "pending")
    set_maintenance_value("attempts", "0")


def has_pending_indicators() -> bool:
    """True when a daily row has a NULL indicator stamp.

    Diagnostic helper only. It does not see a stale stamp, so it must not
    gate the sweep.
    """
    from sqlalchemy import text

    try:
        with _SyncSessionLocal() as db:
            row = db.execute(
                text(
                    "SELECT 1 FROM ticker_daily "
                    "WHERE indicators_updated_at IS NULL LIMIT 1"
                )
            ).first()
            return row is not None
    except Exception as exc:
        logger.warning("has_pending_indicators: %s", exc)
        return False


def sweep_pending_indicators() -> int:
    """Sweep indicator rows left pending by a previous run. Never raises.

    Covers both NULL stamps and stale stamps (a stamp older than the row
    date). A restart after ``done`` skips Stage 3, so this repairs the
    backlog before the normal stages run. Returns the swept symbol count,
    0 when there is nothing to do, or -1 when the sweep failed.
    """
    try:
        from app.services.data_sync.indicators import _run_indicator_sweep

        summary = _run_indicator_sweep(
            job_key="job.ticker_indicators", notify=True
        )
        swept = int((summary or {}).get("success", 0) or 0)
        logger.info("sweep_pending_indicators: swept %d symbol(s)", swept)
        return swept
    except Exception as exc:
        logger.warning("sweep_pending_indicators: %s", exc)
        return -1


def recompute_52w_ranges() -> int:
    """Recompute 52-week high and low from the last 252 daily rows."""
    from sqlalchemy import text

    sql = text(
        """
        WITH windowed AS (
            SELECT symbol, date, high, low,
                   ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY date DESC) AS rn
            FROM ticker_daily
            WHERE close IS NOT NULL AND close > 0 AND series = 'EQ'
        ),
        ranked AS (
            SELECT symbol, date, high, low,
                   ROW_NUMBER() OVER (
                       PARTITION BY symbol ORDER BY high DESC, date DESC
                   ) AS hi_rn,
                   ROW_NUMBER() OVER (
                       PARTITION BY symbol ORDER BY low ASC, date DESC
                   ) AS lo_rn
            FROM windowed
            WHERE rn <= 252
        )
        SELECT symbol, MAX(high) AS high_52w, MIN(low) AS low_52w,
               MAX(CASE WHEN hi_rn = 1 THEN date END) AS high_date,
               MAX(CASE WHEN lo_rn = 1 THEN date END) AS low_date
        FROM ranked
        GROUP BY symbol
        """
    )
    now = datetime.now()

    def _as_datetime(value):
        """Normalise a window date to ``datetime``.

        A ``text()`` query bypasses the ORM type map, so SQLite returns the
        stored DATE as an ISO string. Accept a string, a ``date`` or a
        ``datetime``.
        """
        if value is None or isinstance(value, datetime):
            return value
        if isinstance(value, str):
            return datetime.fromisoformat(value[:19])
        return datetime(value.year, value.month, value.day)

    updated = 0
    with _SyncSessionLocal() as db:
        rows = db.execute(sql).all()
        for symbol, high_52w, low_52w, high_date, low_date in rows:
            result = db.execute(
                update(StockUniverse)
                .where(StockUniverse.symbol == symbol)
                .values(
                    high_52w=high_52w,
                    low_52w=low_52w,
                    high_52w_date=_as_datetime(high_date),
                    low_52w_date=_as_datetime(low_date),
                    high_52w_updated_at=now,
                )
            )
            updated += int(result.rowcount or 0)
        db.commit()
    logger.info("recompute_52w_ranges: updated %d symbol(s)", updated)
    return updated


def guard_future_news(now: Optional[datetime] = None) -> int:
    """Delete news rows with a publish date more than one day ahead."""
    cutoff = (now or datetime.now()) + timedelta(days=1)
    try:
        with _SyncSessionLocal() as db:
            result = db.execute(
                delete(NewsArticle).where(
                    NewsArticle.publish_date.isnot(None),
                    NewsArticle.publish_date > cutoff,
                )
            )
            db.commit()
            count = int(result.rowcount or 0)
    except Exception as exc:
        logger.warning("guard_future_news: %s", exc)
        return 0
    if count:
        logger.info("guard_future_news: removed %d future-dated row(s)", count)
    return count


def sync_watchlist_filings(resume_after: Optional[str] = None) -> tuple[int, Optional[str]]:
    """Refresh stale corporate filings for watchlist symbols.

    Returns ``(fetched, last_symbol)``. The caller stores ``last_symbol``
    as the resume checkpoint.
    """
    from app.services.nse_client import nse_client
    from app.services.ticker_warehouse import get_watchlist_symbols

    symbols = get_watchlist_symbols()
    if not symbols:
        return 0, None
    stale_after = datetime.now() - timedelta(days=30)
    with _SyncSessionLocal() as db:
        fetched = {
            row[0]
            for row in db.execute(
                select(CorporateFiling.symbol).where(
                    CorporateFiling.last_fetched_at.isnot(None),
                    CorporateFiling.last_fetched_at >= stale_after,
                )
            ).all()
        }
    pending = [s for s in symbols if s not in fetched]
    if resume_after and resume_after in pending:
        pending = pending[pending.index(resume_after) + 1 :]

    count = 0
    last: Optional[str] = None
    for symbol in pending[:50]:
        try:
            csv_text = nse_client.get_corporate_filing_comparison(symbol)
        except Exception as exc:
            logger.warning("sync_watchlist_filings: %s failed: %s", symbol, exc)
            last = symbol
            continue
        if not csv_text:
            last = symbol
            continue
        with _SyncSessionLocal() as db:
            record = db.get(CorporateFiling, symbol)
            if record is None:
                record = CorporateFiling(
                    symbol=symbol, csv_data=csv_text, last_fetched_at=datetime.now()
                )
                db.add(record)
            else:
                record.csv_data = csv_text
                record.last_fetched_at = datetime.now()
            db.commit()
        count += 1
        last = symbol
    logger.info("sync_watchlist_filings: refreshed %d filing(s)", count)
    return count, last


# ---------------------------------------------------------------------------
# Maintenance pipeline
# ---------------------------------------------------------------------------

def _full_indicator_rebuild(stage: int) -> None:
    """Rewrite every daily indicator row once, with a symbol checkpoint."""
    from app.services import indicators as svc_indicators

    with _SyncSessionLocal() as db:
        symbols = list(
            db.execute(
                select(TickerDaily.symbol).distinct().order_by(TickerDaily.symbol.asc())
            ).scalars().all()
        )
    if not symbols:
        # An empty warehouse must not keep maintenance required forever.
        set_maintenance_value("indicator_version", str(INDICATOR_VERSION))
        return

    last_item = get_stage_item(stage)
    start = 0
    if last_item and last_item in symbols:
        start = symbols.index(last_item) + 1

    total = len(symbols)
    failures = _int_value("rebuild_failures")
    # The allowance stays below the symbol count so a small database
    # cannot stamp the version while every symbol fails.
    allowed = min(max(10, total // 100), total - 1)
    checkpoint_blocked = False
    for index in range(start, total):
        if _shutdown_requested():
            logger.info("maintenance: indicator rebuild paused at shutdown")
            return
        symbol = symbols[index]
        try:
            updates = svc_indicators.prepare_daily_indicator_updates(symbol)
            svc_indicators.flush_daily_indicator_updates(updates)
        except Exception as exc:
            failures += 1
            checkpoint_blocked = True
            set_maintenance_value("rebuild_failures", str(failures))
            logger.warning("maintenance: indicator rebuild failed for %s: %s", symbol, exc)
            if failures > allowed:
                raise RuntimeError(
                    f"indicator rebuild failed for {failures} symbol(s) (limit {allowed})"
                ) from exc
        # Never move the checkpoint past a failed symbol.
        if not checkpoint_blocked and (index % 25 == 0 or index == total - 1):
            set_stage_item(stage, symbol)
        if index % 25 == 0 or index == total - 1:
            start_pct, end_pct = _STAGE_PROGRESS[stage]
            pct = start_pct + int((index + 1) / total * (end_pct - start_pct))
            from app.jobs.runner import update_job_status_sync

            update_job_status_sync(
                JOB_KEY,
                "running",
                progress=pct,
                message=f"Rebuilding indicators {index + 1}/{total}",
            )
            set_maintenance_value("message", f"Stage {stage}/9: indicators {index + 1}/{total}")

    set_maintenance_value("indicator_version", str(INDICATOR_VERSION))
    set_maintenance_value("rebuild_failures", "0")
    if failures:
        logger.warning(
            "maintenance: indicator rebuild skipped %d/%d symbol(s)", failures, total
        )
        set_maintenance_value(
            "notice", f"Indicator rebuild skipped {failures} symbol(s)."
        )


def _ticker_maintenance_sync() -> None:
    """Run the automatic repair set. This function never raises."""
    from app.jobs.runner import update_job_status_sync
    from app.services.data_sync import gap_fill
    from app.services.data_sync.backfill import _ticker_backfill_sync
    from app.services.data_sync.indicators import _ticker_indicators_sync
    from app.services.data_sync.scores import _ticker_scores_sync

    _consume_force_retry()
    status = get_maintenance_status()
    if status["state"] == "done" and not status["required"]:
        update_job_status_sync(JOB_KEY, "idle", progress=100, message="Data maintenance not required")
        return
    if status["state"] == "failed" and status["attempts"] >= MAX_ATTEMPTS:
        update_job_status_sync(
            JOB_KEY,
            "failed",
            progress=0,
            message=(status["notice"] or "Data maintenance failed")[:128],
        )
        return

    attempts = status["attempts"]
    current_stage = status["stage"] if status["state"] in ("pending", "running", "failed") else 0
    set_maintenance_value("state", "running")
    set_maintenance_value("notice", "")
    set_maintenance_value("message", "Data maintenance starting")
    update_job_status_sync(JOB_KEY, "running", progress=0, message="Data maintenance starting")

    try:
        # Persisted, not local: a crash after stage 2 must still force the
        # rebuild on the next start.
        history_repaired = get_maintenance_value("history_repaired") == "1"

        # Stage 1 — bulk bhavcopy gap fill for missing sessions. A long
        # absence needs more than one capped pass, so keep filling until the
        # window closes, the app stops, or a fetch fails.
        if not _stage_already_done(current_stage, 1):
            _enter_stage(1)
            _progress_text(1, "filling daily gaps")
            gaps_before = gap_fill.find_daily_gap_dates()
            set_maintenance_value("gap_sessions", str(len(gaps_before)))
            if gaps_before:
                history_repaired = True
                set_maintenance_value("history_repaired", "1")
            remaining = 0
            for _round in range(12):
                remaining = gap_fill._ticker_daily_gap_fill_sync()
                if remaining == 0 or _shutdown_requested():
                    break
                if not gap_fill.find_daily_gap_dates():
                    remaining = 0
                    break
            if remaining:
                # Gaps remain, so this run is not finished. Keep the state
                # pending and let the next start continue from the checkpoint.
                set_maintenance_value("state", "pending")
                set_maintenance_value(
                    "message",
                    f"Gap fill paused with {remaining} date(s) left",
                )
                set_stage_item(1, "")
                update_job_status_sync(
                    JOB_KEY,
                    "waiting",
                    progress=0,
                    message=f"Gap fill paused with {remaining} date(s) left"[:128],
                )
                return
            set_stage_item(1, "")
            set_maintenance_value("stage", "2")

        # Stage 2 — residual per-symbol backfill, then internal gap repair.
        if not _stage_already_done(current_stage, 2):
            # Stage 2 owns its own checkpoint key.
            gap_resume = get_stage_item(2) if current_stage >= 2 else None
            _enter_stage(2)
            _progress_text(2, "backfilling residual symbols")
            _ticker_backfill_sync()

            from app.services import ticker_warehouse

            gap_symbols = gap_fill.find_internal_gap_symbols(max_symbols=100)
            if gap_resume and gap_resume in gap_symbols:
                gap_symbols = gap_symbols[gap_symbols.index(gap_resume) + 1 :]
            repaired = 0
            for symbol in gap_symbols:
                try:
                    ticker_warehouse.backfill_symbol(symbol, deep_repair=True)
                    repaired += 1
                except Exception as exc:
                    logger.warning(
                        "maintenance: internal gap repair failed for %s: %s", symbol, exc
                    )
                set_stage_item(2, symbol)
            logger.info(
                "maintenance: repaired %d/%d internal-gap symbol(s)",
                repaired,
                len(gap_symbols),
            )
            if repaired:
                history_repaired = True
                set_maintenance_value("history_repaired", "1")
            set_stage_item(2, "")
            set_maintenance_value("stage", "3")

        # Stage 3 — indicators for new or null rows.
        if not _stage_already_done(current_stage, 3):
            _enter_stage(3)
            _progress_text(3, "updating pending indicators")
            _ticker_indicators_sync()
            set_maintenance_value("stage", "4")

        # Stage 4 — one-time formula rebuild. History repair changes old
        # closes, so their stored indicators are stale. Force the rebuild
        # when stage 1 or 2 changed history.
        if not _stage_already_done(current_stage, 4) and (
            history_repaired or _int_value("indicator_version") < INDICATOR_VERSION
        ):
            _enter_stage(4)
            _progress_text(4, "rebuilding indicators")
            _full_indicator_rebuild(4)
            set_maintenance_value("stage", "5")

        # A crash can resume past stage 4 with an old indicator version.
        # Never mark the run done with stale indicators.
        if _int_value("indicator_version") < INDICATOR_VERSION:
            set_maintenance_value("stage", "4")
            _full_indicator_rebuild(4)

        # Stage 5 — scores, snapshot and reconciliation.
        if not _stage_already_done(current_stage, 5):
            _enter_stage(5)
            _progress_text(5, "rebuilding scores")
            _ticker_scores_sync()
            set_maintenance_value("stage", "6")

        # Stage 6 — 52-week ranges.
        if not _stage_already_done(current_stage, 6):
            _enter_stage(6)
            _progress_text(6, "recomputing 52-week ranges")
            recompute_52w_ranges()
            set_maintenance_value("stage", "7")

        # Stage 7 — intraday fill, watchlist first and bounded.
        if not _stage_already_done(current_stage, 7):
            _enter_stage(7)
            _progress_text(7, "filling watchlist intraday")
            from app.services.data_sync.intraday import _ticker_intraday_update_sync

            _ticker_intraday_update_sync(
                intervals=["1h", "W", "M"],
                scope="watchlist",
                smart=True,
                job_key="job.ticker_intraday_update",
            )
            set_maintenance_value("stage", "8")

        # Stage 8 — corporate filings and the future-news guard.
        if not _stage_already_done(current_stage, 8):
            filings_resume = get_stage_item(8)
            _enter_stage(8)
            _progress_text(8, "syncing filings and news dates")
            while True:
                if _shutdown_requested():
                    set_maintenance_value("state", "pending")
                    return
                fetched, last = sync_watchlist_filings(resume_after=filings_resume)
                if last:
                    set_stage_item(8, last)
                if fetched == 0 or last is None:
                    break
                filings_resume = last
            guard_future_news()
            set_stage_item(8, "")
            set_maintenance_value("stage", "9")

        # Stage 9 — one catch-up alert scan and the read-only notice.
        if not _stage_already_done(current_stage, 9):
            _enter_stage(9)
            _progress_text(9, "running alert catch-up")
            try:
                from app.workers.notification_cycles import (
                    _ticker_indicator_notification_cycle,
                )

                _ticker_indicator_notification_cycle()
            except Exception as exc:
                logger.warning("maintenance: alert catch-up failed: %s", exc)

            behind = _int_value("gap_sessions")
            if behind > 0:
                set_maintenance_value(
                    "notice",
                    (
                        f"Derived data was rebuilt after a {behind}-session gap. "
                        "Alerts ran one catch-up scan. Missed sessions were not replayed."
                    ),
                )
            set_maintenance_value("stage", "9")

        if _shutdown_requested():
            set_maintenance_value("state", "pending")
            set_maintenance_value("message", "Data maintenance paused at shutdown")
            update_job_status_sync(
                JOB_KEY,
                "waiting",
                progress=0,
                message="Data maintenance paused at shutdown",
            )
            return

        set_maintenance_value("version", str(MAINTENANCE_VERSION))
        set_maintenance_value("state", "done")
        set_maintenance_value("stage", "9")
        for _stage_no in range(1, 10):
            set_stage_item(_stage_no, "")
        set_maintenance_value("item", "")
        set_maintenance_value("attempts", "0")
        set_maintenance_value("history_repaired", "")
        set_maintenance_value("message", "Data maintenance complete")
        update_job_status_sync(JOB_KEY, "idle", progress=100, message="Data maintenance complete")
        logger.info("maintenance: complete")
    except Exception as exc:
        logger.exception("maintenance: stage failed")
        attempts += 1
        set_maintenance_value("attempts", str(attempts))
        if attempts >= MAX_ATTEMPTS:
            notice = (
                "Data maintenance failed after three starts. "
                "The last good data is unchanged. "
                "The app retries automatically after the next update."
            )
            set_maintenance_value("state", "failed")
            set_maintenance_value("message", str(exc)[:400])
            set_maintenance_value("notice", notice)
            update_job_status_sync(
                JOB_KEY, "failed", progress=0, message=notice[:128], error=str(exc)[:400]
            )
        else:
            set_maintenance_value("state", "pending")
            set_maintenance_value("message", f"Data maintenance paused: {str(exc)[:300]}")
            update_job_status_sync(
                JOB_KEY,
                "waiting",
                progress=0,
                message=f"Data maintenance will retry on next start ({attempts}/{MAX_ATTEMPTS})",
            )
