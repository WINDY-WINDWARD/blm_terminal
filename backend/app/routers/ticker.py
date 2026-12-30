"""Router for ticker warehouse endpoints."""

import asyncio
import json
import logging
from datetime import date, datetime, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.concurrency import run_in_threadpool

from app.auth import get_admin_user
from app.models.user import User

from app.schemas.ticker import (
    IntradayCandleRow,
    IntradayOHLCVResponse,
    MomentumLeaderboardResponse,
    MomentumScoreResponse,
    Position52wResponse,
    ReturnsResponse,
    ScreenerResponse,
    SectorReturnsResponse,
    StreakResponse,
    TickerDailyRow,
    TickerLatestResponse,
    TickerOHLCVResponse,
    TickerStatusResponse,
    TriggerResponse,
    UniverseReturnsResponse,
)
from app.services import ticker_warehouse
from app.services import returns as returns_service
from app.services import momentum as momentum_service
from app.services import indicators as indicators_service
from app.services import screener as screener_service
from app.services.nse_charting_client import (
    ChartingUpstreamError,
    ScripcodeNotFound,
    api_now_s,
    fetch_candles_async,
    to_api_ms,
    to_api_s,
)
from app.jobs.runner import trigger_job

router = APIRouter(prefix="/ticker", tags=["ticker"])
_background_tasks = set()


def _row_to_schema(row: dict) -> TickerDailyRow:
    """Convert a dict row to TickerDailyRow schema."""
    return TickerDailyRow(
        symbol=row["symbol"],
        Date=row["date"],
        series=row["series"],
        open=row["open"],
        high=row["high"],
        low=row["low"],
        close=row["close"],
        volume=row["volume"],
        value=row["value"],
        source=row["source"],
    )


@router.get("/ohlcv/{symbol}", response_model=TickerOHLCVResponse)
async def get_ohlcv(
    symbol: str,
    from_date: Optional[str] = None,
    to_date: Optional[str] = None,
) -> TickerOHLCVResponse:
    """Get OHLCV data for a symbol within a date range."""
    from_date_obj: Optional[ date] = None
    to_date_obj: Optional[date] = None

    if from_date:
        try:
            from_date_obj = datetime.strptime(from_date, "%d-%m-%Y").date()
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid from_date format. Use DD-MM-YYYY",
            )

    if to_date:
        try:
            to_date_obj = datetime.strptime(to_date, "%d-%m-%Y").date()
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid to_date format. Use DD-MM-YYYY",
            )

    # 1. On-Demand Staleness Check & Coalesced Lazy Fetch
    is_stale = False
    try:
        from app.services.coalesce import coalesce
        latest_candle = await asyncio.to_thread(ticker_warehouse.get_latest_candle, symbol)
        latest_date = latest_candle["date"] if latest_candle else None
        last_trading_day = await asyncio.to_thread(ticker_warehouse.get_last_trading_day)

        if not latest_date or latest_date < last_trading_day:
            is_stale = True
            days_to_fetch = (last_trading_day - latest_date).days + 5 if latest_date else 365
            logging.getLogger(__name__).info(
                f"[get_ohlcv] Daily cache stale for {symbol} (latest: {latest_date}, target: {last_trading_day}). "
                f"Scheduling coalesced on-demand backfill for {days_to_fetch} days."
            )
            # Trigger coalesced background fetch so initial request does not hang if data is already available
            async def _do_fetch():
                await asyncio.to_thread(ticker_warehouse.backfill_symbol, symbol, days_to_fetch)
                try:
                    from app.routers.market_ws import broadcast_market_update
                    await broadcast_market_update(symbol)
                except Exception as e:
                    logging.getLogger(__name__).error(f"[get_ohlcv] WS broadcast failed for {symbol}: {e}")

            task = asyncio.create_task(coalesce(f"ohlcv_{symbol}", _do_fetch))
            # Store strong reference to task to avoid garbage collection mid-execution
            _background_tasks.add(task)
            task.add_done_callback(_background_tasks.discard)
    except Exception as exc:
        logging.getLogger(__name__).warning("[get_ohlcv] On-demand check/backfill failed for %s: %s", symbol, exc)

    # 2. Serve from Database immediately (Stale-While-Revalidate)
    candles = await asyncio.to_thread(
        ticker_warehouse.get_ohlcv, symbol, from_date_obj, to_date_obj
    )

    # 2b. No-store backfill: if the requested window starts before stored
    # history, fetch the missing older span from NSE Charting and prepend it
    # WITHOUT persisting (extended history is memory-only on the client).
    # Fetched in <=365d chunks: NSE truncates oversize single requests.
    # The forward on-demand backfill above is untouched.
    if from_date_obj is not None:
        earliest_stored = candles[0]["date"] if candles else (to_date_obj or date.today())
        if from_date_obj < earliest_stored:
            try:
                span_from = from_date_obj
                # Clamp a single no-store fetch to ~3 years server-side.
                clamp = earliest_stored - timedelta(days=3 * 365)
                if span_from < clamp:
                    span_from = clamp
                span_to = earliest_stored - timedelta(days=1)
                f_from = to_api_s(int(datetime.combine(span_from, datetime.min.time(), tzinfo=timezone.utc).timestamp()))
                f_to = to_api_s(int(datetime.combine(span_to, datetime.max.time(), tzinfo=timezone.utc).timestamp()))
                if f_to >= f_from:
                    raw_old = await _fetch_nse_chunked(symbol, "D", f_from, f_to, "daily")
                    seen_dates = {c["date"] for c in candles}
                    extra = []
                    for c in raw_old or []:
                        ts_ms = c.get("time_ms")
                        if not ts_ms:
                            continue
                        dt = datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc).date()
                        if dt < span_from or dt > span_to or dt in seen_dates:
                            continue
                        seen_dates.add(dt)
                        close_val = float(c.get("close", 0))
                        volume_val = int(c.get("volume", 0))
                        extra.append({
                            "symbol": symbol,
                            "date": dt,
                            "series": c.get("series", "EQ"),
                            "open": float(c.get("open", 0)),
                            "high": float(c.get("high", 0)),
                            "low": float(c.get("low", 0)),
                            "close": close_val,
                            "volume": volume_val,
                            "value": close_val * volume_val,
                            "source": "nse_charting_nostore",
                        })
                    extra.sort(key=lambda r: r["date"])
                    candles = extra + candles
                    logging.getLogger(__name__).info(
                        "[get_ohlcv] No-store backfill for %s: +%d rows (%s..%s)",
                        symbol, len(extra), span_from, span_to,
                    )
            except Exception as exc:
                logging.getLogger(__name__).warning(
                    "[get_ohlcv] No-store backfill failed for %s: %s", symbol, exc
                )

    candle_rows = [_row_to_schema(c) for c in candles]

    return TickerOHLCVResponse(
        symbol=symbol,
        from_date=candles[0]["date"] if candles else date.today(),
        to_date=candles[-1]["date"] if candles else date.today(),
        candles=candle_rows,
        count=len(candle_rows),
        is_stale=is_stale,
    )


@router.get("/ohlcv/{symbol}/latest", response_model=TickerLatestResponse)
async def get_latest(symbol: str) -> TickerLatestResponse:
    """Get the most recent OHLCV candle for a symbol."""
    candle = await asyncio.to_thread(ticker_warehouse.get_latest_candle, symbol)

    if not candle:
        return TickerLatestResponse(
            symbol=symbol,
            Date=None,
            open=None,
            high=None,
            low=None,
            close=None,
            volume=None,
            value=None,
        )

    return TickerLatestResponse(
        symbol=candle["symbol"],
        Date=candle["date"],
        open=candle["open"],
        high=candle["high"],
        low=candle["low"],
        close=candle["close"],
        volume=candle["volume"],
        value=candle["value"],
    )


@router.get("/status", response_model=TickerStatusResponse)
async def get_status() -> TickerStatusResponse:
    """Get warehouse status and statistics."""
    status_data = await asyncio.to_thread(ticker_warehouse.get_warehouse_status)

    return TickerStatusResponse(
        total_rows=status_data["total_rows"],
        symbols_covered=status_data["symbols_covered"],
        symbols_current=status_data["symbols_current"],
        symbols_stale=status_data["symbols_stale"],
        universe_count=status_data["universe_count"],
        last_trading_day=status_data["last_trading_day"],
        latest_date=status_data["latest_date"],
        last_update_time=status_data["last_update_time"],
        backfill_pending=status_data["backfill_pending"],
        backfill_progress_percent=status_data["backfill_progress_percent"],
        watchlist_symbols_covered=status_data["watchlist_symbols_covered"],
        watchlist_symbols_total=status_data["watchlist_symbols_total"],
        watchlist_symbols_current=status_data["watchlist_symbols_current"],
        days_behind_breakdown=status_data["days_behind_breakdown"],
        intraday_stats=status_data["intraday_stats"],
    )


@router.post("/trigger-backfill", response_model=TriggerResponse)
async def trigger_backfill(admin: User = Depends(get_admin_user)) -> TriggerResponse:
    """Manually trigger a backfill job run."""
    try:
        await trigger_job("job.ticker_backfill")
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to trigger backfill: {str(e)}",
        )

    return TriggerResponse(
        job_key="job.ticker_backfill",
        status="triggered",
        message="Backfill job triggered successfully",
    )


@router.post("/trigger-daily-update", response_model=TriggerResponse)
async def trigger_daily_update(admin: User = Depends(get_admin_user)) -> TriggerResponse:
    """Manually trigger a daily update job run."""
    try:
        await trigger_job("job.ticker_daily_update")
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to trigger daily update: {str(e)}",
        )

    return TriggerResponse(
        job_key="job.ticker_daily_update",
        status="triggered",
        message="Daily update job triggered successfully",
    )


@router.get("/returns/{symbol}", response_model=ReturnsResponse)
async def get_returns(symbol: str) -> ReturnsResponse:
    """Get multi-period returns for a symbol (1d, 1w, 1m, 3m, 6m, 1y)."""
    data = await asyncio.to_thread(returns_service.get_returns, symbol.upper())
    return ReturnsResponse(
        symbol=data["symbol"],
        d1=data.get("1d"),
        d1w=data.get("1w"),
        d1m=data.get("1m"),
        d3m=data.get("3m"),
        d6m=data.get("6m"),
        d1y=data.get("1y"),
        latest_date=data.get("latest_date"),
    )


@router.get("/returns-bulk")
async def get_returns_bulk(
    symbols: str = Query(..., description="Comma-separated symbols, e.g. RELIANCE,TCS,INFY"),
) -> list[ReturnsResponse]:
    """Get multi-period returns for multiple symbols."""
    symbol_list = [s.strip().upper() for s in symbols.split(",") if s.strip()]
    results = await asyncio.to_thread(returns_service.get_returns_bulk, symbol_list)
    return [
        ReturnsResponse(
            symbol=r["symbol"],
            d1=r.get("1d"),
            d1w=r.get("1w"),
            d1m=r.get("1m"),
            d3m=r.get("3m"),
            d6m=r.get("6m"),
            d1y=r.get("1y"),
            latest_date=r.get("latest_date"),
        )
        for r in results
    ]


@router.get("/universe-returns", response_model=UniverseReturnsResponse)
async def get_universe_returns(
    period: str = Query("1m", description="Return period: 1d, 1w, 1m, 3m, 6m, 1y"),
    sort_by: str = Query("return", description="Field to sort by"),
    order: str = Query("desc", description="Sort order: asc or desc"),
    limit: int = Query(50, ge=1, le=200, description="Max results"),
) -> UniverseReturnsResponse:
    """Get ranked returns across the universe."""
    results = await asyncio.to_thread(returns_service.get_universe_returns, period, sort_by, order, limit)
    return UniverseReturnsResponse(
        period=period,
        count=len(results),
        results=results,
    )


@router.get("/sector-returns", response_model=SectorReturnsResponse)
async def get_sector_returns(
    period: str = Query("1m", description="Return period: 1d, 1w, 1m, 3m, 6m, 1y"),
) -> SectorReturnsResponse:
    """Get average and median returns by sector."""
    results = await asyncio.to_thread(returns_service.get_sector_returns, period)
    return SectorReturnsResponse(
        period=period,
        results=results,
    )


@router.get("/position/52w/{symbol}", response_model=Position52wResponse)
async def get_52w_position(symbol: str) -> Position52wResponse:
    """Get 52-week high/low position for a symbol."""
    data = await asyncio.to_thread(returns_service.get_52w_position, symbol.upper())
    return Position52wResponse(
        symbol=data["symbol"],
        high_52w=data.get("high_52w"),
        low_52w=data.get("low_52w"),
        high_52w_date=data.get("high_52w_date"),
        low_52w_date=data.get("low_52w_date"),
        current_close=data.get("current_close"),
        pct_from_52w_high=data.get("pct_from_52w_high"),
        pct_from_52w_low=data.get("pct_from_52w_low"),
        is_52w_high=data.get("is_52w_high", False),
        is_52w_low=data.get("is_52w_low", False),
    )


@router.get("/momentum-score/{symbol}", response_model=MomentumScoreResponse)
async def get_momentum_score(symbol: str) -> MomentumScoreResponse:
    """Get composite momentum score for a symbol."""
    data = await asyncio.to_thread(momentum_service.get_momentum_score, symbol.upper())
    return MomentumScoreResponse(
        symbol=data["symbol"],
        score=data.get("score"),
        rank=data.get("rank"),
        universe_size=data.get("universe_size"),
        reason=data.get("reason"),
        components=data.get("components"),
    )


@router.get("/momentum-leaderboard", response_model=MomentumLeaderboardResponse)
async def get_momentum_leaderboard(
    limit: int = Query(50, ge=1, le=200, description="Max results"),
) -> MomentumLeaderboardResponse:
    """Get top N symbols by momentum score."""
    results = await asyncio.to_thread(momentum_service.get_momentum_leaderboard, limit)
    return MomentumLeaderboardResponse(
        count=len(results),
        results=results,
    )


@router.get("/indicators/{symbol}")

async def get_indicators(
    symbol: str,
    interval: str = Query("1d", description="Interval: 1d (default), 1h, W, M"),
) -> dict:
    """Get technical indicators for a symbol (RSI, MACD, Bollinger Bands, ATR, etc.).

    Interval:
      - 1d: reads from ticker_daily (original behaviour)
      - 1h, W, M: reads from ticker_intraday with computed indicators
    """
    sym = symbol.upper()
    iv = interval.lower()
    if iv == "1d":
        return await asyncio.to_thread(indicators_service.get_indicators, sym)
    if iv in ("1h", "w", "m"):
        return await asyncio.to_thread(indicators_service.get_intraday_indicators, sym, iv)
    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail=f"Invalid interval '{interval}'. Must be one of: 1d, 1h, W, M",
    )


@router.get("/streaks/{symbol}", response_model=StreakResponse)
async def get_streaks(symbol: str) -> StreakResponse:
    """Get streak metrics for a symbol (consecutive up/down days, volume streaks, etc.)."""
    data = await asyncio.to_thread(returns_service.get_streak_tracking, symbol.upper())
    return StreakResponse(
        symbol=data["symbol"],
        consecutive_up_days=data.get("consecutive_up_days", 0),
        consecutive_down_days=data.get("consecutive_down_days", 0),
        consecutive_volume_up_days=data.get("consecutive_volume_up_days", 0),
        days_since_52w_high=data.get("days_since_52w_high"),
    )


@router.get("/screener/sectors")
async def get_screener_sectors() -> dict:
    """Return the list of distinct sector values present in the screener cache.

    Used by the frontend TQL autocomplete to populate sector value suggestions.
    """
    sectors = await run_in_threadpool(screener_service.get_screener_sectors)
    return {"sectors": sectors}


@router.get("/screener", response_model=ScreenerResponse)
async def get_screener(
    pct_change_today_min: Optional[float] = Query(None, description="Min % change today"),
    pct_change_today_max: Optional[float] = Query(None, description="Max % change today"),
    pct_change_1w_min: Optional[float] = Query(None, description="Min % change 1W"),
    pct_change_1w_max: Optional[float] = Query(None, description="Max % change 1W"),
    pct_change_1m_min: Optional[float] = Query(None, description="Min % change 1M"),
    pct_change_1m_max: Optional[float] = Query(None, description="Max % change 1M"),
    pct_change_3m_min: Optional[float] = Query(None, description="Min % change 3M"),
    pct_change_3m_max: Optional[float] = Query(None, description="Max % change 3M"),
    pct_change_6m_min: Optional[float] = Query(None, description="Min % change 6M"),
    pct_change_6m_max: Optional[float] = Query(None, description="Max % change 6M"),
    pct_change_1y_min: Optional[float] = Query(None, description="Min % change 1Y"),
    pct_change_1y_max: Optional[float] = Query(None, description="Max % change 1Y"),
    volume_ratio_min: Optional[float] = Query(None, description="Min volume ratio (today/avg20d)"),
    volume_ratio_max: Optional[float] = Query(None, description="Max volume ratio"),
    pct_from_52w_high_max: Optional[float] = Query(None, description="Max % from 52W high"),
    pct_from_52w_high_min: Optional[float] = Query(None, description="Min % from 52W high"),
    pct_from_52w_low_min: Optional[float] = Query(None, description="Min % from 52W low"),
    pct_from_52w_low_max: Optional[float] = Query(None, description="Max % from 52W low"),
    is_52w_high: Optional[bool] = Query(None, description="Filter for 52W high"),
    is_52w_low: Optional[bool] = Query(None, description="Filter for 52W low"),
    atr_pct_max: Optional[float] = Query(None, description="Max ATR % (volatility)"),
    atr_pct_min: Optional[float] = Query(None, description="Min ATR %"),
    rsi_min: Optional[float] = Query(None, description="Min RSI (14)"),
    rsi_max: Optional[float] = Query(None, description="Max RSI (14)"),
    bb_squeeze: Optional[bool] = Query(None, description="Filter for Bollinger squeeze"),
    pe_min: Optional[float] = Query(None, description="Min PE ratio"),
    pe_max: Optional[float] = Query(None, description="Max PE ratio"),
    sector: Optional[str] = Query(None, description="Filter by sector"),
    industry: Optional[str] = Query(None, description="Filter by industry (partial match)"),
    above_sma50: Optional[bool] = Query(None, description="Price above SMA50"),
    momentum_score_min: Optional[float] = Query(None, description="Min momentum score"),
    min_data_points: Optional[int] = Query(None, description="Min data points required"),
    filters_json: Optional[str] = Query(None, description='JSON dict of additional filters (e.g. {"rsi_1h_min":70,"rsi_W_min":60})'),
    tql: Optional[str] = Query(None, description='Ticker Query Language expression e.g. RSI > 60 AND Sector = "Banks"'),
    default_interval: str = Query("1d", description="Default interval for un-prefixed TQL indicator fields (1d, 1h, W, M)"),
    sort_by: str = Query("symbol", description="Sort field"),
    order: str = Query("asc", description="Sort order"),
    limit: int = Query(50, ge=1, le=200, description="Max results"),
) -> ScreenerResponse:
    """Run screener with filters.

    Legacy individual query params (rsi_min, atr_pct_max, etc.) continue to work.
    Use ``filters_json`` to pass cross-timeframe filters like ``{"rsi_1h_min":70}``.
    Pass ``tql`` for a Ticker Query Language expression — takes precedence over all other filter params.
    """
    # TQL takes precedence over legacy params
    if tql and tql.strip():
        try:
            result = await run_in_threadpool(
                screener_service.run_screener_tql,
                tql.strip(), default_interval, sort_by, order, limit
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return ScreenerResponse(
            count=result["count"],
            returned=result["returned"],
            filters_applied=result["filters_applied"],
            results=result["results"],
        )

    filters = {}
    if filters_json:
        try:
            extra = json.loads(filters_json)
            if isinstance(extra, dict):
                filters.update(extra)
        except json.JSONDecodeError:
            raise HTTPException(status_code=400, detail="Invalid filters_json: must be a JSON object")
    if pct_change_today_min is not None:
        filters["pct_change_today_min"] = pct_change_today_min
    if pct_change_today_max is not None:
        filters["pct_change_today_max"] = pct_change_today_max
    if pct_change_1w_min is not None:
        filters["pct_change_1w_min"] = pct_change_1w_min
    if pct_change_1w_max is not None:
        filters["pct_change_1w_max"] = pct_change_1w_max
    if pct_change_1m_min is not None:
        filters["pct_change_1m_min"] = pct_change_1m_min
    if pct_change_1m_max is not None:
        filters["pct_change_1m_max"] = pct_change_1m_max
    if pct_change_3m_min is not None:
        filters["pct_change_3m_min"] = pct_change_3m_min
    if pct_change_3m_max is not None:
        filters["pct_change_3m_max"] = pct_change_3m_max
    if pct_change_6m_min is not None:
        filters["pct_change_6m_min"] = pct_change_6m_min
    if pct_change_6m_max is not None:
        filters["pct_change_6m_max"] = pct_change_6m_max
    if pct_change_1y_min is not None:
        filters["pct_change_1y_min"] = pct_change_1y_min
    if pct_change_1y_max is not None:
        filters["pct_change_1y_max"] = pct_change_1y_max
    if volume_ratio_min is not None:
        filters["volume_ratio_min"] = volume_ratio_min
    if volume_ratio_max is not None:
        filters["volume_ratio_max"] = volume_ratio_max
    if pct_from_52w_high_max is not None:
        filters["pct_from_52w_high_max"] = pct_from_52w_high_max
    if pct_from_52w_high_min is not None:
        filters["pct_from_52w_high_min"] = pct_from_52w_high_min
    if pct_from_52w_low_min is not None:
        filters["pct_from_52w_low_min"] = pct_from_52w_low_min
    if pct_from_52w_low_max is not None:
        filters["pct_from_52w_low_max"] = pct_from_52w_low_max
    if is_52w_high is not None:
        filters["is_52w_high"] = is_52w_high
    if is_52w_low is not None:
        filters["is_52w_low"] = is_52w_low
    if atr_pct_max is not None:
        filters["atr_pct_max"] = atr_pct_max
    if atr_pct_min is not None:
        filters["atr_pct_min"] = atr_pct_min
    if rsi_min is not None:
        filters["rsi_min"] = rsi_min
    if rsi_max is not None:
        filters["rsi_max"] = rsi_max
    if bb_squeeze is not None:
        filters["bb_squeeze"] = bb_squeeze
    if pe_min is not None:
        filters["pe_min"] = pe_min
    if pe_max is not None:
        filters["pe_max"] = pe_max
    if sector is not None:
        filters["sector"] = sector
    if industry is not None:
        filters["industry"] = industry
    if above_sma50 is not None:
        filters["above_sma50"] = above_sma50
    if momentum_score_min is not None:
        filters["momentum_score_min"] = momentum_score_min
    if min_data_points is not None:
        filters["min_data_points"] = min_data_points

    result = await run_in_threadpool(screener_service.run_screener, filters, sort_by, order, limit)
    return ScreenerResponse(
        count=result["count"],
        returned=result["returned"],
        filters_applied=result["filters_applied"],
        results=result["results"],
    )


# ---------------------------------------------------------------------------
# Intraday / Weekly / Monthly OHLCV endpoint
# ---------------------------------------------------------------------------

_IST = ZoneInfo("Asia/Kolkata")
_VALID_INTRADAY_INTERVALS = {"1m", "5m", "15m", "30m", "1h", "W", "M"}
_PASS_THROUGH_INTERVALS = {"1m", "5m", "15m", "30m"}

def _is_market_hours() -> bool:
    """Return True if current IST time is within NSE trading hours (09:15–15:30 Mon–Fri)."""
    now_ist = datetime.now(_IST)
    if now_ist.weekday() >= 5:  # Saturday=5, Sunday=6
        return False
    market_open  = now_ist.replace(hour=9,  minute=15, second=0, microsecond=0)
    market_close = now_ist.replace(hour=15, minute=30, second=0, microsecond=0)
    return market_open <= now_ist <= market_close


# Max NSE Charting span per single request, by interval (seconds). NSE
# silently caps/truncates oversize windows, so no-store backfill loops in
# chunks of at most this size. Values mirror the proven warehouse/default
# windows (daily ~365d single-shot, pass-through defaults).
_NOSTORE_CHUNK_SPAN_S = {
    "1m": 5 * 86400,
    "5m": 15 * 86400,
    "15m": 30 * 86400,
    "30m": 30 * 86400,
    "1h": 90 * 86400,
    "D": 365 * 86400,
    "W": 365 * 86400,
}
_NOSTORE_MAX_CHUNKS = 40


async def _fetch_nse_chunked(
    symbol: str, interval: str, from_s: int, to_s: int, tag: str
) -> list:
    """Fetch [from_s, to_s] (unix seconds) from NSE Charting in capped chunks.

    Per-chunk failures log a warning and continue with the next chunk, so one
    bad window never kills the whole backfill. Returns concatenated raw rows
    (possibly empty). Never touches the DB.
    """
    span = _NOSTORE_CHUNK_SPAN_S.get(interval, 30 * 86400)
    rows: list = []
    cur = from_s
    n = 0
    log = logging.getLogger(__name__)
    while cur < to_s and n < _NOSTORE_MAX_CHUNKS:
        chunk_to = min(cur + span, to_s)
        n += 1
        try:
            chunk = await fetch_candles_async(symbol, interval, from_ts=cur, to_ts=chunk_to)
            if chunk:
                rows.extend(chunk)
        except Exception as exc:
            log.warning(
                "[nostore:%s] chunk %d [%d..%d] failed for %s/%s: %s",
                tag, n, cur, chunk_to, symbol, interval, exc,
            )
        cur = chunk_to
    return rows


@router.get("/intraday/{symbol}", response_model=IntradayOHLCVResponse)
async def get_intraday_ohlcv(
    symbol: str,
    interval: str = Query(..., description="Interval: 1m, 5m, 15m, 30m, 1h, W, or M"),
    from_ts: Optional[int] = Query(None, description="Start time (Unix ms)"),
    to_ts: Optional[int] = Query(None, description="End time (Unix ms)"),
) -> IntradayOHLCVResponse:
    """Get intraday/weekly/monthly OHLCV candles for a symbol.

    Pass-through mode (1m, 5m, 15m, 30m): Fetches directly from NSE Charting without saving to DB.
    Cached mode (1h, W, M): Fetches delta from NSE Charting, upserts to local DB, and returns stitched history.
    """
    symbol = symbol.upper()

    if interval not in _VALID_INTRADAY_INTERVALS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid interval '{interval}'. Must be one of: {sorted(_VALID_INTRADAY_INTERVALS)}",
        )

    valid_from_ts: Optional[int] = from_ts if isinstance(from_ts, (int, float)) else None
    valid_to_ts: Optional[int] = to_ts if isinstance(to_ts, (int, float)) else None

    # Client windows arrive as true-UTC epoch ms: shift them once here so
    # every downstream NSE window and DB read uses the API's IST frame.
    # 0 stays falsy: it means "no explicit window" (default lookback), the
    # same as the pre-contract behavior.
    if valid_from_ts:
        valid_from_ts = to_api_ms(valid_from_ts)
    if valid_to_ts:
        valid_to_ts = to_api_ms(valid_to_ts)

    now_ts = api_now_s()
    req_to_ts = int(valid_to_ts / 1000) if valid_to_ts else now_ts

    if interval in _PASS_THROUGH_INTERVALS:
        # Pass-through logic: do not use local SQLite DB.
        # Explicit scroll-back windows are fetched in NSE-safe chunks (NSE
        # truncates oversize single requests, which used to return only the
        # newest-capped subset — mostly dupes — so charts never grew).
        if valid_from_ts:
            fetch_from = int(valid_from_ts / 1000)
        else:
            # Default sensible lookbacks if not provided
            days = 5 if interval == "1m" else 15 if interval == "5m" else 30
            fetch_from = now_ts - days * 86400

        try:
            if valid_from_ts and req_to_ts - fetch_from > _NOSTORE_CHUNK_SPAN_S[interval]:
                raw_rows = await _fetch_nse_chunked(symbol, interval, fetch_from, req_to_ts, "passthru")
            else:
                raw_rows = await fetch_candles_async(symbol, interval, from_ts=fetch_from, to_ts=req_to_ts)
        except ScripcodeNotFound as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"No NSE charting scripcode for {symbol}",
            ) from exc
        except (ChartingUpstreamError, ValueError) as exc:
            logging.getLogger(__name__).warning("[intraday] Pass-through live fetch failed for %s/%s: %s", symbol, interval, exc)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"NSE charting upstream unavailable: {str(exc)[:200]}",
            ) from exc

        candle_rows = []
        for c in raw_rows or []:
            try:
                ts_ms = c.get("time_ms")
                if not ts_ms:
                    continue
                candle_rows.append(IntradayCandleRow(
                    timestamp=int(ts_ms),
                    open=c.get("open", 0),
                    high=c.get("high", 0),
                    low=c.get("low", 0),
                    close=c.get("close", 0),
                    volume=c.get("volume", 0),
                ))
            except Exception:
                continue
        return IntradayOHLCVResponse(symbol=symbol, interval=interval, candles=candle_rows, count=len(candle_rows))

    else:
        # Cached mode: 1h, W, M
        latest_rows_map = await asyncio.to_thread(ticker_warehouse.get_intraday_latest, [symbol], [interval], 1)
        latest_candle_list = latest_rows_map.get((symbol, interval), [])
        
        latest_ts = 0
        if latest_candle_list:
            # DB timestamps are already in the API frame: do not shift them.
            dt_utc = latest_candle_list[0].timestamp.replace(tzinfo=timezone.utc)
            latest_ts = int(dt_utc.timestamp())

        fetch_from = 0
        if latest_ts > 0:
            fetch_from = latest_ts
        elif interval == "1h":
            fetch_from = now_ts - 90 * 86400
        else:
            fetch_from = 0

        # Always attempt delta fetch to ensure latest data on demand
        try:
            raw_rows = await fetch_candles_async(symbol, interval, from_ts=fetch_from, to_ts=now_ts)
            if raw_rows:
                await asyncio.to_thread(ticker_warehouse.upsert_intraday, symbol, interval, raw_rows)
        except ValueError as exc:
            logging.getLogger(__name__).warning("[intraday] Delta live fetch failed for %s/%s: %s - serving from cache", symbol, interval, exc)

        # No-store backward fill (1h only): the cached delta above only
        # fetches forward, so an explicit from_ts older than the standard
        # 90d seed window is served straight from NSE WITHOUT upserting.
        # Extended history is memory-only on the client, never persisted.
        nostore_rows: list = []
        if interval == "1h" and valid_from_ts:
            seed_cutoff_ms = (now_ts - 90 * 86400) * 1000
            if valid_from_ts < seed_cutoff_ms:
                try:
                    back_from_s = int(valid_from_ts / 1000)
                    floor_s = now_ts - 3 * 365 * 86400
                    back_from = max(back_from_s, floor_s)
                    # Cap at the seed cutoff: the DB-backed delta above
                    # already covers everything newer, so only fetch the
                    # pre-seed prefix from NSE (daily-path parity).
                    seed_cutoff_s = int(seed_cutoff_ms / 1000)
                    req_to_s = int(valid_to_ts / 1000) if valid_to_ts else now_ts
                    back_to = min(req_to_s, seed_cutoff_s)
                    if back_to > back_from:
                        raw_old = await _fetch_nse_chunked(symbol, interval, back_from, back_to, "hourly")
                        seen_ts = set()
                        for c in raw_old or []:
                            try:
                                ts_ms = c.get("time_ms")
                                if not ts_ms or ts_ms in seen_ts:
                                    continue
                                if ts_ms < valid_from_ts or (valid_to_ts and ts_ms > valid_to_ts):
                                    continue
                                seen_ts.add(ts_ms)
                                nostore_rows.append(IntradayCandleRow(
                                    timestamp=int(ts_ms),
                                    open=c.get("open", 0),
                                    high=c.get("high", 0),
                                    low=c.get("low", 0),
                                    close=c.get("close", 0),
                                    volume=c.get("volume", 0),
                                ))
                            except Exception:
                                continue
                        logging.getLogger(__name__).info(
                            "[intraday] No-store backward fill for %s/%s: +%d rows",
                            symbol, interval, len(nostore_rows),
                        )
                except Exception as exc:
                    logging.getLogger(__name__).warning("[intraday] No-store backward fill failed for %s/%s: %s", symbol, interval, exc)

        # No-store backward fill (W): same shape as 1h — an explicit from_ts
        # older than the oldest stored weekly bar is served straight from NSE
        # WITHOUT upserting. Chunked (365d).
        if interval == "W" and valid_from_ts:
            try:
                w_floor_s = now_ts - 3 * 365 * 86400
                w_back_from = max(int(valid_from_ts / 1000), w_floor_s)
                w_back_to = int(valid_to_ts / 1000) if valid_to_ts else now_ts
                if w_back_to > w_back_from:
                    w_raw = await _fetch_nse_chunked(symbol, "W", w_back_from, w_back_to, "weekly")
                    w_seen = {r.timestamp for r in nostore_rows}
                    for c in w_raw or []:
                        try:
                            ts_ms = c.get("time_ms")
                            if not ts_ms or ts_ms in w_seen:
                                continue
                            if ts_ms < valid_from_ts or (valid_to_ts and ts_ms > valid_to_ts):
                                continue
                            w_seen.add(ts_ms)
                            nostore_rows.append(IntradayCandleRow(
                                timestamp=int(ts_ms),
                                open=c.get("open", 0),
                                high=c.get("high", 0),
                                low=c.get("low", 0),
                                close=c.get("close", 0),
                                volume=c.get("volume", 0),
                            ))
                        except Exception:
                            continue
                    logging.getLogger(__name__).info(
                        "[intraday] No-store weekly fill for %s: +%d rows",
                        symbol, len(nostore_rows),
                    )
            except Exception as exc:
                logging.getLogger(__name__).warning("[intraday] No-store weekly fill failed for %s: %s", symbol, exc)

        candles = await asyncio.to_thread(
            ticker_warehouse.get_intraday, symbol, interval, from_ts=valid_from_ts, to_ts=valid_to_ts
        )
        candle_rows = [
            IntradayCandleRow(
                timestamp=c["timestamp"],
                open=c["open"],
                high=c["high"],
                low=c["low"],
                close=c["close"],
                volume=c["volume"],
            )
            for c in candles
        ]
        if nostore_rows:
            have = {r.timestamp for r in candle_rows}
            merged = [r for r in nostore_rows if r.timestamp not in have] + candle_rows
            merged.sort(key=lambda r: r.timestamp)
            candle_rows = merged

    return IntradayOHLCVResponse(
        symbol=symbol,
        interval=interval,
        candles=candle_rows,
        count=len(candle_rows),
    )