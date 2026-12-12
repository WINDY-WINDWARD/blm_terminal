"""Golden tests for the Wilder RSI implementation.

The reference function below is a literal transcription of Wilder's
definition. It uses a recursive running average, not the helper in
``app.services.indicators``. The production helpers must match it.

Regression context: the old code ran the Wilder update on gains and losses
that were already Wilder-smoothed. That double smoothing moved RSI by more
than 5 points on real symbols. These tests fail if the double pass returns.
"""
from __future__ import annotations

import random
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.services.indicators import _calculate_rsi, _series_rsi  # noqa: E402


def reference_rsi(closes: list[float], period: int = 14) -> float | None:
    """Wilder RSI with one smoothing pass, written independently."""
    if len(closes) < period + 28:
        return None
    deltas = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    gains = [d if d > 0 else 0.0 for d in deltas]
    losses = [-d if d < 0 else 0.0 for d in deltas]

    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for i in range(period, len(deltas)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period

    if avg_loss == 0:
        return 100.0
    return round(100 - 100 / (1 + avg_gain / avg_loss), 2)


def _random_closes(n: int, seed: int) -> list[float]:
    rng = random.Random(seed)
    price = 100.0
    out = []
    for _ in range(n):
        price = max(1.0, price * (1 + rng.gauss(0.0004, 0.018)))
        out.append(price)
    return out


@pytest.mark.parametrize("period", [2, 7, 14])
@pytest.mark.parametrize("n", [42, 60, 100, 250, 500, 1500])
def test_scalar_matches_reference(period: int, n: int) -> None:
    closes = _random_closes(n, seed=period * 1000 + n)
    assert _calculate_rsi(closes, period) == reference_rsi(closes, period)


@pytest.mark.parametrize("n", [42, 60, 100, 250, 500, 1500])
def test_series_matches_reference_at_tail(n: int) -> None:
    closes = _random_closes(n, seed=n)
    series = _series_rsi(closes)
    assert series[-1] == reference_rsi(closes)
    assert series[-1] == _calculate_rsi(closes)


def test_series_warmup_gate_is_preserved() -> None:
    closes = _random_closes(60, seed=5)
    series = _series_rsi(closes)
    # 14 + 27 = row 41 is the first row with a value.
    assert all(v is None for v in series[:41])
    assert series[41] is not None


def test_monotonic_gains_return_100() -> None:
    closes = [100.0 + i for i in range(80)]
    assert _calculate_rsi(closes) == 100.0
    assert _series_rsi(closes)[-1] == 100.0


def test_monotonic_losses_return_zero() -> None:
    closes = [200.0 - i for i in range(80)]
    assert _calculate_rsi(closes) == 0.0


def test_short_series_returns_none() -> None:
    assert _calculate_rsi([100.0 + i for i in range(41)]) is None
    assert all(v is None for v in _series_rsi([100.0 + i for i in range(41)]))


def _legacy_calculate_rsi(closes: list[float], period: int = 14) -> float | None:
    """Exact copy of the double-smoothing code that shipped before the fix."""
    if len(closes) < period + 28:
        return None
    gains, losses = [], []
    for i in range(1, len(closes)):
        d = closes[i] - closes[i - 1]
        gains.append(max(d, 0.0))
        losses.append(max(-d, 0.0))
    if len(gains) < period:
        return None
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period

    def smooth(values: list[float]) -> list[float]:
        if not values or len(values) < period:
            return []
        alpha = 1.0 / period
        out = [values[0]]
        for v in values[1:]:
            out.append(alpha * v + (1 - alpha) * out[-1])
        return out

    for g, l in zip(smooth(gains[period:]), smooth(losses[period:])):
        avg_gain = (avg_gain * (period - 1) + g) / period
        avg_loss = (avg_loss * (period - 1) + l) / period
    if avg_loss == 0:
        return 100.0
    return round(100 - 100 / (1 + avg_gain / avg_loss), 2)


def test_double_smoothing_is_gone() -> None:
    closes = _random_closes(120, seed=99)
    assert _calculate_rsi(closes) == reference_rsi(closes)
    assert _calculate_rsi(closes) != _legacy_calculate_rsi(closes)
