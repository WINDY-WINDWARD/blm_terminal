"""NSE Charting API client — fetches OHLCV candles from charting.nseindia.com.

Two-step process:
  1. Resolve symbol → scripcode (NSE internal token) via symbolsDynamic endpoint.
  2. Fetch OHLCV candles via symbolHistoricalData endpoint.

Scripcode values are cached in memory for the lifetime of the process — they
never change for a given symbol, so there is no need for DB persistence.

All calls are synchronous (uses requests, not httpx) because this client is
called from background threads and sync warehouse functions, not async handlers.
The async wrapper `fetch_candles_async` is provided for use from FastAPI routes.
"""

import asyncio
import base64
import logging
import threading
import time
from datetime import datetime, timezone
from typing import Any, Optional
from zoneinfo import ZoneInfo

import requests

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_BASE_URL = "https://charting.nseindia.com"
_SYMBOLS_ENDPOINT = "/v1/exchanges/symbolsDynamic"
_HISTORY_ENDPOINT = "/v1/charts/symbolHistoricalData"

_DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)

# Rate-limit: minimum seconds between consecutive requests
_REQUEST_DELAY_SECONDS = 0.1

# Series suffix fallback order — mirrors NSEClient.SERIES_PREFERENCE
_SERIES_FALLBACK: list[str] = ["EQ", "BE", "SM", "ST"]

# Interval → (chartType, timeInterval) mapping.
# NSE contract change (2026-11-13): intraday chartType "I" requires timeInterval
# in SECONDS, not minutes. Daily/weekly/monthly stay at "1".
INTERVAL_PARAMS: dict[str, tuple[str, str]] = {
    "1m":  ("I", "60"),
    "5m":  ("I", "300"),
    "15m": ("I", "900"),
    "30m": ("I", "1800"),
    "1h":  ("I", "3600"),
    "D":   ("D", "1"),
    "W":   ("W", "1"),
    "M":   ("M", "1"),
}

# ---------------------------------------------------------------------------
# NSE API time/token helpers
#
# NSE contract change (2026-11-13): symbolHistoricalData requires
#   - token = base64("{scripcode}-{DDMMYYYY}") with today's IST date,
#   - fromDate/toDate as epoch seconds shifted by +5h30m (IST wall clock
#     expressed as epoch seconds).
# Returned candle `time` values are also IST-shifted epoch ms; they are stored
# unchanged (pass-through).
# ---------------------------------------------------------------------------

_IST_OFFSET_S = 19800  # UTC+5:30 in seconds


def api_now_s() -> int:
    """Current time in the API's IST frame (unix seconds)."""
    return int(datetime.now(timezone.utc).timestamp()) + _IST_OFFSET_S


def to_api_s(ts: int) -> int:
    """Convert a true-UTC unix seconds value into the API's IST frame."""
    return ts + _IST_OFFSET_S


def to_api_ms(ts_ms: int) -> int:
    """Convert a true-UTC unix milliseconds value into the API's IST frame."""
    return ts_ms + _IST_OFFSET_S * 1000


def _api_token(scripcode: str, now_ist: datetime | None = None) -> str:
    """Build the base64 scripcode-and-date token the API now expects."""
    if now_ist is None:
        now_ist = datetime.now(ZoneInfo("Asia/Kolkata"))
    date_str = now_ist.strftime("%d%m%Y")
    return base64.b64encode(f"{scripcode}-{date_str}".encode()).decode()


# ---------------------------------------------------------------------------
# Module-level scripcode cache: symbol → (scripcode, series) or None (known-bad)
# Storing None for failed lookups prevents repeated 4-series probe on every call.
# ---------------------------------------------------------------------------
_scripcode_cache: dict[str, tuple[str, str] | None] = {}

# Timestamp of the last outbound HTTP request (for rate limiting)
_last_request_time: float = 0.0
_session = requests.Session()


def _rate_limit() -> None:
    """Sleep if needed to honour _REQUEST_DELAY_SECONDS between calls."""
    global _last_request_time
    elapsed = time.monotonic() - _last_request_time
    if elapsed < _REQUEST_DELAY_SECONDS:
        time.sleep(_REQUEST_DELAY_SECONDS - elapsed)
    _last_request_time = time.monotonic()


def _build_headers(symbol: str) -> dict[str, str]:
    return {
        "User-Agent": _DEFAULT_USER_AGENT,
        "Referer": f"https://charting.nseindia.com/?symbol={symbol}-EQ",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-US,en;q=0.9",
        "Origin": "https://charting.nseindia.com",
    }


# ---------------------------------------------------------------------------
# Scripcode resolution
# ---------------------------------------------------------------------------

class ChartingUpstreamError(ValueError):
    """NSE charting API failed (network, timeout, HTTP error, bad payload)."""


class ScripcodeNotFound(ValueError):
    """The symbol has no matching scripcode across the probed series."""


_SCRIPCODE_TIMEOUT_S = 5.0
_NEGATIVE_CACHE_TTL_S = 300.0
_scripcode_negative_until: dict[str, float] = {}
_scripcode_locks: dict[str, threading.Lock] = {}
_scripcode_locks_guard = threading.Lock()


def _symbol_lock(symbol: str) -> threading.Lock:
    with _scripcode_locks_guard:
        lock = _scripcode_locks.get(symbol)
        if lock is None:
            lock = threading.Lock()
            _scripcode_locks[symbol] = lock
        return lock


def _lookup_scripcode_for_nse_symbol(nse_symbol: str, symbol: str) -> str | None:
    url = f"{_BASE_URL}{_SYMBOLS_ENDPOINT}"
    params = {"symbol": nse_symbol, "segment": ""}
    _rate_limit()
    try:
        resp = _session.get(url, params=params, headers=_build_headers(symbol), timeout=_SCRIPCODE_TIMEOUT_S)
        status_code = getattr(resp, "status_code", 200)
        if status_code >= 500 or status_code == 429:
            raise ChartingUpstreamError(f"HTTP {status_code} for {nse_symbol}")
        if status_code >= 400:
            return None
        data = resp.json()
    except ChartingUpstreamError:
        raise
    except Exception as exc:
        raise ChartingUpstreamError(f"scripcode lookup failed for {nse_symbol}: {exc}") from exc

    entries = data.get("data", []) if isinstance(data, dict) else []
    if not entries:
        return None
    code = str(entries[0].get("scripcode", ""))
    return code if code else None


def get_scripcode(symbol: str, series: str | None = None) -> tuple[str, str]:
    """Return (scripcode, resolved_series) for *symbol*.

    Positive hits are cached for the process lifetime. Confirmed not-found
    results use a short negative TTL. Transport and HTTP failures are never
    cached. Concurrent callers for one symbol share a single probe.
    """
    cached = _scripcode_cache.get(symbol)
    if cached is not None:
        return cached
    neg_until = _scripcode_negative_until.get(symbol)
    if neg_until is not None:
        if time.monotonic() < neg_until:
            raise ScripcodeNotFound(f"[nse_charting] no scripcode found for {symbol} (cached failure)")
        _scripcode_negative_until.pop(symbol, None)

    with _symbol_lock(symbol):
        cached = _scripcode_cache.get(symbol)
        if cached is not None:
            return cached
        neg_until = _scripcode_negative_until.get(symbol)
        if neg_until is not None and time.monotonic() < neg_until:
            raise ScripcodeNotFound(f"[nse_charting] no scripcode found for {symbol} (cached failure)")

        parts = symbol.rsplit("-", 1)
        symbol_has_known_series = len(parts) == 2 and parts[1] in _SERIES_FALLBACK
        symbol_has_other_suffix = len(parts) == 2 and parts[1] not in _SERIES_FALLBACK

        candidates: list[tuple[str, str]] = []
        if series and series not in _SERIES_FALLBACK:
            candidates.append((f"{symbol}-{series}", series))
        elif series:
            for s in [series] + [s for s in _SERIES_FALLBACK if s != series]:
                candidates.append((f"{symbol}-{s}", s))

        if symbol_has_known_series:
            known_s = parts[1]
            candidates.append((symbol, known_s))
            base = parts[0]
            for s in _SERIES_FALLBACK:
                if s != known_s:
                    candidates.append((f"{base}-{s}", s))
        elif symbol_has_other_suffix:
            base = parts[0]
            for s in _SERIES_FALLBACK:
                candidates.append((f"{base}-{s}", s))
        else:
            for s in _SERIES_FALLBACK:
                candidates.append((f"{symbol}-{s}", s))

        seen: set[tuple[str, str]] = set()
        deduped: list[tuple[str, str]] = []
        for c in candidates:
            if c not in seen:
                seen.add(c)
                deduped.append(c)

        for nse_symbol, resolved_s in deduped:
            code = _lookup_scripcode_for_nse_symbol(nse_symbol, symbol)
            if code:
                _scripcode_cache[symbol] = (code, resolved_s)
                _scripcode_negative_until.pop(symbol, None)
                logger.debug("[nse_charting] scripcode %s -> %s (series=%s)", symbol, code, resolved_s)
                return code, resolved_s

        _scripcode_negative_until[symbol] = time.monotonic() + _NEGATIVE_CACHE_TTL_S
        raise ScripcodeNotFound(
            f"[nse_charting] no scripcode found for {symbol} (tried {[c[0] for c in deduped]})"
        )


# ---------------------------------------------------------------------------
# Candle fetch
# ---------------------------------------------------------------------------

def fetch_candles(
    symbol: str,
    interval: str,
    from_ts: int = 0,
    to_ts: Optional[int] = None,
    series: str | None = None,
) -> list[dict[str, Any]]:
    """Fetch OHLCV candles from NSE charting API.

    Args:
        symbol:   NSE ticker (e.g. "RELIANCE").
        interval: One of the INTERVAL_PARAMS keys ("1h", "W", "M", etc.).
        from_ts:  Start time as Unix *seconds* in the API's IST frame
                  (0 = all available history). Use api_now_s() / to_api_s()
                  to build true-UTC values into this frame.
        to_ts:    End time as Unix *seconds* in the API's IST frame
                  (None → current time in that frame).
        series:   NSE series hint (e.g. "EQ", "BE"). If None, tries EQ first
                  then falls back through BE, SM, ST automatically.

    Returns:
        List of dicts: [{time_ms, open, high, low, close, volume}, ...]
        Ordered oldest → newest. Empty list if no data.

    Raises:
        ValueError: if interval unknown or API returns non-OK status.
    """
    if interval not in INTERVAL_PARAMS:
        raise ValueError(f"[nse_charting] unknown interval: {interval!r}")

    chart_type, time_interval = INTERVAL_PARAMS[interval]

    if to_ts is None:
        to_ts = api_now_s()

    scripcode, resolved_series = get_scripcode(symbol, series=series)

    url = f"{_BASE_URL}{_HISTORY_ENDPOINT}"
    # from_ts/to_ts arrive in the API's IST frame (unix seconds). Use
    # api_now_s() / to_api_s() at the call site to build them. Sending raw
    # values keeps from_ts=0 (full history) meaningful and avoids a double
    # shift. Every caller converts true-UTC bounds before this call (the
    # router, warehouse intraday, and warehouse daily backfill).
    params = {
        "token": _api_token(scripcode),
        "fromDate": str(from_ts),
        "toDate": str(to_ts),
        "symbol": f"{symbol}-{resolved_series}",
        "symbolType": "Equity",
        "chartType": chart_type,
        "timeInterval": time_interval,
    }

    _rate_limit()
    try:
        resp = _session.get(url, params=params, headers=_build_headers(symbol), timeout=30)
        resp.raise_for_status()
        payload = resp.json()
    except Exception as exc:
        raise ChartingUpstreamError(f"[nse_charting] candle fetch failed for {symbol}/{interval}: {exc}") from exc

    if not payload.get("status"):
        raise ChartingUpstreamError(f"[nse_charting] API returned status=false for {symbol}/{interval}")

    raw_candles: list[dict] = payload.get("data", [])

    if not raw_candles:
        logger.warning(
            "[nse_charting] %s/%s returned 0 candles for window %s..%s (contract change or no data)",
            symbol, interval, from_ts, to_ts,
        )

    result = []
    for c in raw_candles:
        try:
            result.append({
                "time_ms": int(c["time"]),
                "open":    float(c["open"]),
                "high":    float(c["high"]),
                "low":     float(c["low"]),
                "close":   float(c["close"]),
                "volume":  int(c.get("volume", 0)),
            })
        except (KeyError, TypeError, ValueError) as exc:
            logger.warning("[nse_charting] skipping malformed candle %s: %s", c, exc)

    logger.debug(
        "[nse_charting] %s/%s from_ts=%s → %d candles",
        symbol, interval, from_ts, len(result),
    )
    return result


# ---------------------------------------------------------------------------
# Async wrapper (for use from FastAPI async route handlers)
# ---------------------------------------------------------------------------

async def fetch_candles_async(
    symbol: str,
    interval: str,
    from_ts: int = 0,
    to_ts: Optional[int] = None,
    series: str | None = None,
) -> list[dict[str, Any]]:
    """Async wrapper around fetch_candles — runs in a thread pool executor."""
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(
        None, lambda: fetch_candles(symbol, interval, from_ts, to_ts, series)
    )


async def get_scripcode_async(symbol: str, series: str | None = None) -> tuple[str, str]:
    """Async wrapper around get_scripcode."""
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(None, lambda: get_scripcode(symbol, series))
