"""Data-health read model for the Jobs UI and support checks.

The function is read-only.  It reports freshness, indicator coverage, score
anchors and the automatic maintenance state.  The endpoint never writes.

Keep the queries narrow.  ``ticker_daily`` holds about two million rows, so
freshness buckets come from one grouped ``MAX(date)`` scan and null-indicator
counts use a bounded date range.
"""
from __future__ import annotations

import logging
from datetime import timedelta
from typing import Optional

from sqlalchemy import case, func, select

from app.database import _SyncSessionLocal


logger = logging.getLogger(__name__)

WATCHLIST_PROBE = ("SIEMENS", "BSE", "INDIGO", "MAXHEALTH", "POLYCAB", "TCS")
_NULL_INDICATOR_LOOKBACK_DAYS = 60


def _max_score_date(db) -> Optional[object]:
    from app.models.ticker import TickerScore

    return db.execute(select(func.max(TickerScore.compute_date))).scalar()


def _freshness_buckets(db, latest) -> dict:
    """Count symbols by sessions behind the latest stored session."""
    from app.models.ticker import TickerDaily

    if latest is None:
        return {"current": 0, "behind_1": 0, "behind_2_5": 0, "behind_gt_5": 0}

    # Session thresholds come from the stored calendar, not wall-clock dates.
    dates = list(
        db.execute(
            select(TickerDaily.date)
            .where(TickerDaily.close.is_not(None), TickerDaily.close > 0)
            .distinct()
            .order_by(TickerDaily.date.desc())
            .limit(6)
        ).scalars()
    )
    behind_1 = dates[1] if len(dates) > 1 else latest
    behind_5 = dates[5] if len(dates) > 5 else dates[-1]

    substr = (
        select(TickerDaily.symbol, func.max(TickerDaily.date).label("d"))
        .group_by(TickerDaily.symbol)
        .subquery()
    )
    row = db.execute(
        select(
            func.sum(case((substr.c.d >= latest, 1), else_=0)),
            func.sum(case((substr.c.d == behind_1, 1), else_=0)),
            func.sum(
                case(
                    (
                        (substr.c.d >= behind_5) & (substr.c.d < behind_1),
                        1,
                    ),
                    else_=0,
                )
            ),
            func.sum(case((substr.c.d < behind_5, 1), else_=0)),
        ).select_from(substr)
    ).one()
    return {
        "current": int(row[0] or 0),
        "behind_1": int(row[1] or 0),
        "behind_2_5": int(row[2] or 0),
        "behind_gt_5": int(row[3] or 0),
        "thresholds": {
            "latest": str(latest),
            "behind_1": str(behind_1),
            "behind_5": str(behind_5),
        },
    }


def _indicator_coverage(db, latest) -> dict:
    from app.models.ticker import TickerDaily

    null_filter = TickerDaily.rsi_14.is_(None)
    stale_filter = TickerDaily.indicators_updated_at.is_(None)
    if latest is not None:
        window_start = latest - timedelta(days=_NULL_INDICATOR_LOOKBACK_DAYS)
        null_filter = null_filter & (TickerDaily.date >= window_start)
        stale_filter = stale_filter & (TickerDaily.date >= window_start)
    null_rows = db.execute(
        select(func.count()).select_from(TickerDaily).where(null_filter)
    ).scalar() or 0
    stale_rows = db.execute(
        select(func.count()).select_from(TickerDaily).where(stale_filter)
    ).scalar() or 0
    return {
        "null_rsi_rows_window": int(null_rows),
        "never_updated_rows_window": int(stale_rows),
    }


def _score_health(db) -> dict:
    from app.models.ticker import TickerScore

    latest = _max_score_date(db)
    if latest is None:
        return {"compute_date": None, "rows": 0, "missing_price_asof": 0}
    rows = db.execute(
        select(func.count()).select_from(TickerScore).where(TickerScore.compute_date == latest)
    ).scalar() or 0
    missing = db.execute(
        select(func.count())
        .select_from(TickerScore)
        .where(TickerScore.compute_date == latest, TickerScore.price_asof.is_(None))
    ).scalar() or 0
    return {
        "compute_date": str(latest),
        "rows": int(rows),
        "missing_price_asof": int(missing),
    }


def _intraday_health(db) -> list[dict]:
    from app.models.ticker import TickerIntraday

    out = []
    for interval, symbols, latest in db.execute(
        select(
            TickerIntraday.interval,
            func.count(func.distinct(TickerIntraday.symbol)),
            func.max(TickerIntraday.timestamp),
        ).group_by(TickerIntraday.interval)
    ).all():
        out.append(
            {
                "interval": interval,
                "symbols": int(symbols or 0),
                "latest": str(latest) if latest is not None else None,
            }
        )
    return out


def _watchlist_rsi(db) -> list[dict]:
    """Latest stored RSI for the default watchlist.

    These values are the golden check.  After the formula fix they must match
    standard Wilder RSI.
    """
    from app.models.ticker import TickerDaily

    out: list[dict] = []
    for symbol in WATCHLIST_PROBE:
        row = db.execute(
            select(TickerDaily.date, TickerDaily.close, TickerDaily.rsi_14)
            .where(TickerDaily.symbol == symbol)
            .order_by(TickerDaily.date.desc())
            .limit(1)
        ).first()
        out.append(
            {
                "symbol": symbol,
                "date": str(row[0]) if row else None,
                "close": row[1] if row else None,
                "rsi_14": row[2] if row else None,
            }
        )
    return out


def _config_value(db, key: str) -> Optional[str]:
    from app.models.system_config import SystemConfig

    return db.execute(
        select(SystemConfig.value).where(SystemConfig.key == key)
    ).scalar_one_or_none()


def get_data_health() -> dict:
    """Return the read-only data-health payload."""
    from app.models.corporatefilings import CorporateFiling
    from app.models.news import NewsArticle
    from app.models.ticker import TickerDaily, TickerScreenerSnapshot
    from app.services.data_sync.maintenance import (
        JOB_KEY,
        get_maintenance_status,
    )
    from app.models.notification import GlobalNotification, Notification

    with _SyncSessionLocal() as db:
        latest = db.execute(select(func.max(TickerDaily.date))).scalar()
        snapshot_date = db.execute(
            select(func.max(TickerScreenerSnapshot.last_date))
        ).scalar()
        snapshot_rows = db.execute(
            select(func.count()).select_from(TickerScreenerSnapshot)
        ).scalar() or 0
        last_alert = db.execute(select(func.max(Notification.triggered_at))).scalar()
        last_global = db.execute(
            select(func.max(GlobalNotification.triggered_at))
        ).scalar()
        filing_symbols = db.execute(
            select(func.count(func.distinct(CorporateFiling.symbol)))
        ).scalar() or 0
        future_news = db.execute(
            select(func.count())
            .select_from(NewsArticle)
            .where(NewsArticle.publish_date > func.datetime("now", "+1 day"))
        ).scalar() or 0

        maintenance = get_maintenance_status()
        maintenance["job_key"] = JOB_KEY
        maintenance["reconciliation"] = _config_value(db, "scores.reconciliation")
        maintenance["last_alert_at"] = (
            str(last_alert) if last_alert is not None else None
        )

        return {
            "as_of": str(latest) if latest is not None else None,
            "daily": {
                "max_date": str(latest) if latest is not None else None,
                "symbols": _freshness_buckets(db, latest),
                "indicators": _indicator_coverage(db, latest),
            },
            "scores": _score_health(db),
            "snapshot": {
                "max_last_date": str(snapshot_date) if snapshot_date else None,
                "rows": int(snapshot_rows),
            },
            "intraday": _intraday_health(db),
            "alerts": {
                "max_triggered_at": str(last_alert) if last_alert else None,
                "max_global_triggered_at": str(last_global) if last_global else None,
            },
            "filings": {"symbols": int(filing_symbols)},
            "news": {"future_dated_rows": int(future_news)},
            "maintenance": maintenance,
            "watchlist_rsi": _watchlist_rsi(db),
        }
