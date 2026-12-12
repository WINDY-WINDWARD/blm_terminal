"""Per-batch helper for ticker scores sync."""
from __future__ import annotations

import gc
import logging
from datetime import date, datetime

import pandas as pd
from sqlalchemy import func, select
from sqlalchemy.orm import aliased

from app.database import _SyncSessionLocal
from app.models.ticker import TickerDaily
from app.services.data_sync.score_integrity import (
    TRADING_DAYS,
    clean_frame,
    compute_symbol_returns,
)
from app.services.data_sync.snapshot import _screener_snapshot_sync

logger = logging.getLogger(__name__)

TICKER_SERIES = "EQ"


def _load_batch_records(batch_symbols: list[str]) -> list[dict]:
    """Load the last 253 valid daily rows per symbol."""
    records: list[dict] = []
    with _SyncSessionLocal() as db:
        rn_col = func.row_number().over(
            partition_by=TickerDaily.symbol,
            order_by=TickerDaily.date.desc(),
        ).label("rn")
        ranked_cte = (
            select(TickerDaily, rn_col)
            .where(
                TickerDaily.symbol.in_(batch_symbols),
                TickerDaily.close.isnot(None),
                TickerDaily.close > 0,
                TickerDaily.series == TICKER_SERIES,
            )
            .cte("_ranked")
        )
        RankedTD = aliased(TickerDaily, ranked_cte)
        raw = db.execute(
            select(RankedTD)
            .where(ranked_cte.c.rn <= 253)
            .order_by(RankedTD.symbol, RankedTD.date.desc())
        )
        for r in raw.scalars().yield_per(2000):
            records.append(
                {
                    "symbol": r.symbol,
                    "date": r.date,
                    "open": r.open,
                    "high": r.high,
                    "low": r.low,
                    "close": r.close,
                    "volume": r.volume,
                    "rsi_14": r.rsi_14,
                    "macd": r.macd,
                    "macd_signal": r.macd_signal,
                    "macd_histogram": r.macd_histogram,
                    "bb_middle": r.bb_middle,
                    "bb_upper": r.bb_upper,
                    "bb_lower": r.bb_lower,
                    "bb_width": r.bb_width,
                    "bb_squeeze": r.bb_squeeze,
                    "atr_14": r.atr_14,
                    "atr_percent": r.atr_percent,
                    "vwma_20": r.vwma_20,
                    "hv_20": r.hv_20,
                    "hv_60": r.hv_60,
                    "sharpe_60": r.sharpe_60,
                    "sharpe_126": r.sharpe_126,
                }
            )
    return records


def _process_symbol_batch(
    batch_symbols: list[str],
    compute_date: date,
    now: datetime,
    calendar: list[date],
    calendar_pos: dict[date, int],
) -> tuple[dict[str, dict], int]:
    """Compute anchored returns for one batch.

    Returns ``(per_symbol, anchor_misses)``.
    """
    records = clean_frame(_load_batch_records(batch_symbols))
    if not records:
        return {}, 0

    batch_df = pd.DataFrame(records)
    per_symbol: dict[str, dict] = {}
    anchor_misses = 0

    for symbol, group in batch_df.groupby("symbol", sort=False):
        sym_df = group.sort_values("date")
        dates = list(sym_df["date"])
        closes = [float(c) for c in sym_df["close"]]
        returns, misses, price_asof = compute_symbol_returns(
            dates, closes, calendar, calendar_pos
        )
        anchor_misses += misses

        if len(sym_df) >= 21:
            vol_20 = sym_df["volume"].iloc[-21:-1].mean()
            current_vol = sym_df["volume"].iloc[-1]
            volume_ratio = current_vol / vol_20 if vol_20 and vol_20 > 0 else None
        else:
            volume_ratio = None

        row = {
            "symbol": symbol,
            "compute_date": compute_date,
            "computed_at": now,
            "price_asof": price_asof,
            "frame_rows": len(sym_df),
            "volume_ratio_20d": volume_ratio,
        }
        row.update(returns)
        per_symbol[symbol] = row

    try:
        _screener_snapshot_sync(batch_df, compute_date, now, skip_progress_update=True)
    except Exception:
        logger.exception("ticker_scores_sync: screener snapshot failed (non-fatal)")

    del batch_df, records
    gc.collect()
    return per_symbol, anchor_misses
