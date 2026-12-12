"""Score anchoring and reconciliation helpers.

Return windows are anchored to the exchange trading calendar, not to row
offsets. A row offset moves when a gap is repaired. A calendar anchor does
not: the 1W return always compares the latest close with the close 5
sessions earlier.

The calendar is built from the stored daily rows: every date that has at
least one positive close. If a symbol has no valid close on the anchor
date, the return is ``None`` and the anchor is counted as a miss. The code
never falls back to a nearby session.
"""
from __future__ import annotations

import logging
from datetime import date
from typing import Iterable, Optional

from sqlalchemy import select

from app.database import _SyncSessionLocal
from app.models.ticker import TickerDaily, TickerScore

logger = logging.getLogger(__name__)

# Sessions per window. Names match the ``ticker_scores`` column suffixes.
TRADING_DAYS: dict[str, int] = {
    "1d": 1,
    "1w": 5,
    "1m": 20,
    "3m": 60,
    "6m": 120,
    "1y": 252,
}

# Reconciliation tolerance in percentage points.
RECONCILIATION_TOLERANCE = 0.01


class ScoreReconciliationError(RuntimeError):
    """Raised when a cached return disagrees with its stored prices."""


def load_trading_calendar() -> list[date]:
    """Return every date with at least one positive close, ascending."""
    with _SyncSessionLocal() as db:
        rows = db.execute(
            select(TickerDaily.date)
            .where(TickerDaily.close.isnot(None), TickerDaily.close > 0)
            .distinct()
            .order_by(TickerDaily.date.asc())
        ).scalars().all()
    return list(rows)


def calendar_index(calendar: Iterable[date]) -> dict[date, int]:
    return {d: i for i, d in enumerate(calendar)}


def anchor_date(
    calendar: list[date],
    pos: dict[date, int],
    end_date: date,
    days: int,
) -> Optional[date]:
    """Return the session ``days`` sessions before ``end_date``."""
    idx = pos.get(end_date)
    if idx is None or idx - days < 0:
        return None
    return calendar[idx - days]


def compute_symbol_returns(
    dates: list[date],
    closes: list[float],
    calendar: list[date],
    pos: Optional[dict[date, int]] = None,
    trading_days: Optional[dict[str, int]] = None,
) -> tuple[dict[str, Optional[float]], int, Optional[date]]:
    """Compute anchored returns for one symbol.

    ``dates`` and ``closes`` must be a clean series: sorted ascending, no
    duplicate dates, positive closes only.

    Returns ``(returns, anchor_misses, price_asof)``. ``returns`` keys are
    ``return_1d`` … ``return_1y``.
    """
    if pos is None:
        pos = calendar_index(calendar)
    windows = trading_days or TRADING_DAYS
    returns: dict[str, Optional[float]] = {}
    misses = 0

    if not dates or not closes:
        return {f"return_{k}": None for k in windows}, 0, None

    end_date = dates[-1]
    end_price = closes[-1]
    close_by_date = dict(zip(dates, closes))

    for key, days in windows.items():
        start = anchor_date(calendar, pos, end_date, days)
        start_price = close_by_date.get(start) if start is not None else None
        if (
            start is None
            or start_price is None
            or end_price is None
            or start_price <= 0
        ):
            returns[f"return_{key}"] = None
            misses += 1
            continue
        returns[f"return_{key}"] = ((end_price - start_price) / start_price) * 100

    return returns, misses, end_date


def clean_frame(rows: list[dict]) -> list[dict]:
    """Filter invalid closes and deduplicate by ``(symbol, date)``.

    The last row for a duplicated date wins. This mirrors the database
    upsert order, where a newer write replaces an older one.
    """
    seen: dict[tuple[str, date], dict] = {}
    for row in rows:
        close = row.get("close")
        if close is None or close <= 0:
            continue
        seen[(row["symbol"], row["date"])] = row
    return sorted(seen.values(), key=lambda r: (r["symbol"], r["date"]))


def reconcile_scores(
    calendar: Optional[list[date]] = None,
    tolerance: float = RECONCILIATION_TOLERANCE,
    symbols: Optional[list[str]] = None,
    persist_result: bool = True,
) -> dict:
    """Recompute every cached return from ``ticker_daily`` and compare.

    Returns a dict with ``checked``, ``mismatches``, ``max_delta``,
    ``anchor_misses`` and ``ok``. When ``persist_result`` is true, the
    summary is written to ``system_config`` under
    ``scores.reconciliation`` for the data-health endpoint.
    """
    if calendar is None:
        calendar = load_trading_calendar()
    if not calendar:
        result = {
            "checked": 0,
            "mismatches": [],
            "max_delta": 0.0,
            "anchor_misses": 0,
            "ok": True,
        }
        return result
    pos = calendar_index(calendar)

    with _SyncSessionLocal() as db:
        score_stmt = select(TickerScore)
        if symbols is not None:
            score_stmt = score_stmt.where(TickerScore.symbol.in_(symbols))
        scores = list(db.execute(score_stmt).scalars().all())

    checked = 0
    max_delta = 0.0
    anchor_misses = 0
    mismatches: list[dict] = []

    rows_by_symbol: dict[str, list] = {}
    with _SyncSessionLocal() as db:
        for score in scores:
            rows_by_symbol[score.symbol] = db.execute(
                select(TickerDaily.date, TickerDaily.close)
                .where(
                    TickerDaily.symbol == score.symbol,
                    TickerDaily.close.isnot(None),
                    TickerDaily.close > 0,
                    TickerDaily.series == "EQ",
                )
                .order_by(TickerDaily.date.desc())
                .limit(253)
            ).all()

    for score in scores:
        rows = sorted(rows_by_symbol.get(score.symbol, []), key=lambda r: r[0])
        dates = [r[0] for r in rows]
        closes = [float(r[1]) for r in rows]
        returns, misses, _ = compute_symbol_returns(dates, closes, calendar, pos)
        anchor_misses += misses
        checked += 1

        for key, recomputed in returns.items():
            stored = getattr(score, key)
            if stored is None and recomputed is None:
                continue
            if stored is None or recomputed is None:
                delta = None
            else:
                delta = abs(float(stored) - float(recomputed))
                max_delta = max(max_delta, delta)
            if delta is None or delta > tolerance:
                mismatches.append(
                    {
                        "symbol": score.symbol,
                        "window": key,
                        "stored": stored,
                        "recomputed": None if recomputed is None else round(recomputed, 4),
                        "delta": None if delta is None else round(delta, 4),
                    }
                )

    result = {
        "checked": checked,
        "mismatches": mismatches[:50],
        "mismatch_count": len(mismatches),
        "max_delta": round(max_delta, 4),
        "anchor_misses": anchor_misses,
        "ok": not mismatches,
    }
    if persist_result:
        try:
            from app.services.data_sync.maintenance import set_maintenance_value

            set_maintenance_value(
                "scores.reconciliation",
                "ok" if result["ok"] else "mismatch",
            )
        except Exception:
            logger.debug("reconcile_scores: could not persist summary", exc_info=True)
    if mismatches:
        logger.warning(
            "reconcile_scores: %d mismatches, max delta %.4f",
            len(mismatches),
            max_delta,
        )
    return result
