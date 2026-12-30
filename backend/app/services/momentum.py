"""Momentum score calculation service.

Momentum reads the precomputed ``ticker_scores`` table. The nightly scores
sync owns return windows, volume ratios and percentile ranks, so a request is
one indexed read instead of thousands of per-symbol return queries.
"""

from bisect import bisect_left
from typing import Optional

from sqlalchemy import select

from app.models.ticker import TickerScore
from app.database import _SyncSessionLocal


def _load_scores() -> list[TickerScore]:
    with _SyncSessionLocal() as db:
        return list(db.execute(select(TickerScore)).scalars().all())


def _percentile_rank(value: Optional[float], sorted_values: list[float]) -> float:
    """Return the percentile rank (0-100) of value in an ascending list."""
    if value is None or not sorted_values:
        return 50.0
    return (bisect_left(sorted_values, value) / len(sorted_values)) * 100


def _component_ranks(row: TickerScore, sorted_3m: list[float],
                     sorted_6m: list[float], sorted_vol: list[float]) -> tuple[float, float, float]:
    return (
        _percentile_rank(row.return_3m, sorted_3m),
        _percentile_rank(row.return_6m, sorted_6m),
        _percentile_rank(row.volume_ratio_20d, sorted_vol),
    )


def get_momentum_score(symbol: str) -> dict:
    """Return the precomputed composite momentum score for one symbol."""
    symbol_upper = symbol.upper()
    rows = _load_scores()
    universe_size = len(rows)

    if universe_size == 0:
        return {
            "symbol": symbol_upper,
            "score": None,
            "rank": None,
            "universe_size": 0,
            "reason": "No precomputed momentum scores available",
        }

    sorted_3m = sorted(r.return_3m for r in rows if r.return_3m is not None)
    sorted_6m = sorted(r.return_6m for r in rows if r.return_6m is not None)
    sorted_vol = sorted(r.volume_ratio_20d for r in rows if r.volume_ratio_20d is not None)

    row = next((r for r in rows if r.symbol == symbol_upper), None)
    if row is None:
        return {
            "symbol": symbol_upper,
            "score": None,
            "rank": None,
            "universe_size": universe_size,
            "reason": "Insufficient data (< 60 days)",
        }
    if row.return_3m is None or row.return_6m is None:
        return {
            "symbol": symbol_upper,
            "score": None,
            "rank": None,
            "universe_size": universe_size,
            "reason": "Insufficient return data",
        }

    rank_3m, rank_6m, rank_vol = _component_ranks(row, sorted_3m, sorted_6m, sorted_vol)
    score = row.momentum_score
    if score is None:
        score = round(0.30 * rank_3m + 0.30 * rank_6m + 0.20 * rank_vol, 1)

    return {
        "symbol": symbol_upper,
        "score": round(float(score), 1),
        "rank": row.momentum_rank,
        "universe_size": row.universe_size or universe_size,
        "components": {
            "rank_3m_return": round(rank_3m, 1),
            "rank_6m_return": round(rank_6m, 1),
            "rank_volume_ratio": round(rank_vol, 1),
        },
    }


def get_momentum_leaderboard(limit: int = 50) -> list[dict]:
    """Return the top N precomputed momentum symbols."""
    rows = [r for r in _load_scores() if r.momentum_score is not None]
    rows.sort(
        key=lambda r: (
            r.momentum_rank is None,
            r.momentum_rank if r.momentum_rank is not None else 0,
            -(r.momentum_score or 0.0),
            r.symbol,
        )
    )
    return [
        {
            "rank": idx + 1,
            "symbol": row.symbol,
            "score": round(float(row.momentum_score or 0.0), 1),
        }
        for idx, row in enumerate(rows[:limit])
    ]
