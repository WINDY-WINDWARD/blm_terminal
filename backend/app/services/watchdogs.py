"""Data and scraper watchdogs.

Each check returns ``ok``, ``warning`` or ``critical`` plus evidence. Checks
run in-process on a 5-minute scheduler and can be triggered from the Jobs page.
A failing check never aborts the other checks.
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Awaitable, Callable

from sqlalchemy import func, select

logger = logging.getLogger(__name__)

_watchdog_lock = asyncio.Lock()
_last_results: list[dict[str, Any]] = []
_last_run: dict[str, Any] | None = None
_history: list[dict[str, Any]] = []

CHECK_TIMEOUT_SECONDS = 25.0


def _sync_session():
    from app.database import _SyncSessionLocal

    return _SyncSessionLocal()


def _result(check_id: str, title: str, category: str, status: str, summary: str,
            evidence: dict[str, Any] | None = None, hint: str | None = None) -> dict[str, Any]:
    return {
        "id": check_id,
        "title": title,
        "category": category,
        "status": status,
        "summary": summary,
        "evidence": evidence or {},
        "hint": hint,
    }


def _check_daily_freshness() -> dict[str, Any]:
    from app.models.ticker import TickerDaily
    from app.services.ticker_warehouse import get_last_trading_day

    last_day = get_last_trading_day()
    since = last_day - timedelta(days=30)
    with _sync_session() as db:
        on_last = db.execute(
            select(func.count(func.distinct(TickerDaily.symbol)))
            .where(TickerDaily.date == last_day)
        ).scalar() or 0
        active = db.execute(
            select(func.count(func.distinct(TickerDaily.symbol)))
            .where(TickerDaily.date >= since)
        ).scalar() or 0
        latest = db.execute(select(func.max(TickerDaily.date))).scalar_one_or_none()
        stale_dates = dict(db.execute(
            select(TickerDaily.date, func.count(func.distinct(TickerDaily.symbol)))
            .where(TickerDaily.date >= since)
            .group_by(TickerDaily.date)
            .order_by(TickerDaily.date.desc())
            .limit(6)
        ).all())
    coverage = (on_last / active) if active else 0.0
    evidence = {
        "last_trading_day": str(last_day),
        "symbols_on_last_day": on_last,
        "active_symbols_30d": active,
        "coverage_pct": round(coverage * 100, 1),
        "latest_stored_date": str(latest) if latest else None,
        "recent_date_counts": {str(k): v for k, v in stale_dates.items()},
    }
    if not active or on_last == 0:
        return _result("data.daily_freshness", "Daily candles freshness", "Data", "critical",
                       f"No daily candles stored for {last_day}.", evidence,
                       "Run the daily update job or check NSE bhavcopy access.")
    if coverage < 0.90:
        return _result("data.daily_freshness", "Daily candles freshness", "Data", "critical",
                       f"Only {on_last} of {active} active symbols ({coverage*100:.0f}%) have {last_day} candles.",
                       evidence, "Trigger ticker_daily_update and verify bhavcopy/equity history writes.")
    if coverage < 0.99:
        return _result("data.daily_freshness", "Daily candles freshness", "Data", "warning",
                       f"Daily coverage for {last_day} is {coverage*100:.1f}%.", evidence,
                       "Investigate symbols missing the latest session.")
    return _result("data.daily_freshness", "Daily candles freshness", "Data", "ok",
                   f"{on_last} symbols have final candles for {last_day}.", evidence)


def _check_scores() -> dict[str, Any]:
    from app.models.ticker import TickerScore
    from app.services.ticker_warehouse import get_last_trading_day

    last_day = get_last_trading_day()
    with _sync_session() as db:
        latest = db.execute(select(func.max(TickerScore.compute_date))).scalar_one_or_none()
        rows = db.execute(select(func.count(TickerScore.id))).scalar() or 0
    evidence = {"last_trading_day": str(last_day), "scores_compute_date": str(latest) if latest else None, "score_rows": rows}
    if latest is None or latest < last_day:
        return _result("data.scores", "Scores and momentum freshness", "Data", "critical",
                       f"Ticker scores are from {latest}, expected {last_day}.", evidence,
                       "Run ticker_scores after daily candles finalize.")
    return _result("data.scores", "Scores and momentum freshness", "Data", "ok",
                   f"{rows} scores computed for {latest}.", evidence)


def _check_breakouts() -> dict[str, Any]:
    from app.models.breakout_snapshot import BreakoutSnapshot
    from app.services.ticker_warehouse import get_last_trading_day

    last_day = get_last_trading_day()
    with _sync_session() as db:
        latest = db.execute(select(func.max(BreakoutSnapshot.snapshot_date))).scalar_one_or_none()
        rows = db.execute(select(func.count(BreakoutSnapshot.id))).scalar() or 0
    evidence = {"last_trading_day": str(last_day), "latest_snapshot": str(latest) if latest else None, "snapshot_rows": rows}
    if latest != last_day:
        return _result("data.breakouts", "Breakout snapshots", "Data", "critical",
                       f"Breakout snapshots are from {latest}, expected {last_day}.", evidence,
                       "Run the global scan cycle after final candles.")
    return _result("data.breakouts", "Breakout snapshots", "Data", "ok",
                   f"Breakout snapshots exist for {latest}.", evidence)


def _check_intraday() -> dict[str, Any]:
    from app.models.ticker import TickerIntraday
    from app.services.ticker_warehouse import get_intraday_reference_start, get_last_trading_day

    last_day = get_last_trading_day()
    reference_start = get_intraday_reference_start("1h", last_day)
    with _sync_session() as db:
        rows = db.execute(
            select(TickerIntraday.symbol, func.max(TickerIntraday.timestamp))
            .where(TickerIntraday.interval == "1h")
            .group_by(TickerIntraday.symbol)
        ).all()
    latest_by_sym = {sym: ts for sym, ts in rows}
    stale = [s for s, ts in latest_by_sym.items() if ts is None or ts < reference_start]
    fresh = len(latest_by_sym) - len(stale)
    evidence = {"symbols_with_1h": len(latest_by_sym), "fresh_symbols": fresh, "stale_symbols": len(stale), "last_trading_day": str(last_day)}
    if not latest_by_sym or fresh == 0:
        return _result("data.intraday", "Intraday 1h freshness", "Data", "critical",
                       "No watchlist symbol has fresh 1h intraday candles.", evidence,
                       "Run ticker_intraday_hourly update.")
    if stale:
        return _result("data.intraday", "Intraday 1h freshness", "Data", "warning",
                       f"{len(stale)} of {len(latest_by_sym)} symbols have stale 1h candles.", evidence,
                       "Run ticker_intraday_hourly update.")
    return _result("data.intraday", "Intraday 1h freshness", "Data", "ok",
                   f"All {fresh} covered symbols have fresh 1h candles.", evidence)


async def _check_iinvest() -> dict[str, Any]:
    from app.services.iinvest_client import get_iinvest_client

    client = get_iinvest_client()
    await client.probe(min_interval_s=30.0)
    h = client.health()
    evidence = h
    if h.get("healthy"):
        return _result("scraper.iinvest", "iinvest data API", "Scrapers", "ok",
                       "iinvest token is valid and the data API responds.", evidence)
    return _result("scraper.iinvest", "iinvest data API", "Scrapers", "critical",
                   f"iinvest is not healthy (HTTP {h.get('last_http_status') or 'none'}).", evidence,
                   "Check token validity, consent, and whether Akamai blocks data.cogencis.com.")


async def _check_screener_trades() -> dict[str, Any]:
    from app.services.screener_client import screener_client

    try:
        data = await asyncio.wait_for(screener_client.get_trades_by_symbol("RELIANCE"), timeout=15)
        parsed = data[0] if isinstance(data, tuple) else data
        counts = {k: len(parsed.get(k, [])) for k in ("insider_trades", "bulk_deals", "block_deals")}
        return _result("scraper.screener_trades", "Screener trades", "Scrapers", "ok",
                       "Screener trades page is reachable and parsed.", {"counts": counts})
    except Exception as exc:
        message = str(exc)
        login_required = any(
            token in message.lower()
            for token in ("authenticated", "login", "sign in", "sign-in", "401", "unauthorized")
        )
        return _result("scraper.screener_trades", "Screener trades", "Scrapers",
                       "warning" if login_required else "critical",
                       f"Screener trades unavailable: {message[:160]}", {"error": message[:300]},
                       "Screener requires a signed-in session. Use NSE deal endpoints as primary.")


def _check_corporate_filings() -> dict[str, Any]:
    from app.models.corporatefilings import CorporateFiling

    year = str(datetime.now(timezone.utc).year)
    with _sync_session() as db:
        record = db.get(CorporateFiling, "RELIANCE")
    csv_text = (record.csv_data if record else "") or ""
    ok = bool(csv_text) and year in csv_text
    evidence = {"has_record": bool(csv_text), "contains_current_year": year in csv_text,
                "last_fetched_at": str(record.last_fetched_at) if record else None,
                "header": csv_text.splitlines()[0][:160] if csv_text else ""}
    if not ok:
        return _result("scraper.corporate_filings", "Corporate filings", "Scrapers", "critical",
                       "Corporate filings CSV has no current-year quarters.", evidence,
                       "Refresh /corporatefilings/RELIANCE from Screener quarterly data.")
    return _result("scraper.corporate_filings", "Corporate filings", "Scrapers", "ok",
                   "Corporate filings include current-year quarters.", evidence)


def _check_news() -> dict[str, Any]:
    from app.models.news import NewsArticle
    from app.services.news_sources import get_all_source_ids

    configured = set(get_all_source_ids())
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    cutoff = now - timedelta(hours=36)
    with _sync_session() as db:
        rows = db.execute(
            select(NewsArticle.source, func.max(NewsArticle.publish_date), func.max(NewsArticle.fetched_at))
            .group_by(NewsArticle.source)
        ).all()
        mc_latest = db.execute(
            select(func.max(NewsArticle.publish_date))
            .where(NewsArticle.source == "moneycontrol_global")
        ).scalar_one_or_none()
    latest_by_source: dict[str, datetime | None] = {s: p for s, p, _f in rows}
    fresh_sources = sorted(s for s in configured if latest_by_source.get(s) and latest_by_source[s] >= cutoff)
    stale_sources = sorted(s for s in configured if s not in fresh_sources)
    mc_ok = bool(mc_latest and mc_latest >= cutoff)
    evidence = {
        "configured_sources": len(configured),
        "fresh_rss_sources": fresh_sources,
        "stale_rss_sources": stale_sources,
        "moneycontrol_latest_publish": str(mc_latest) if mc_latest else None,
    }
    if not mc_ok:
        return _result("news.freshness", "News feeds freshness", "News", "critical",
                       "MoneyControl global news has no article in the last 36 hours.", evidence,
                       "Check job.news and the MoneyControl scraper.")
    if len(fresh_sources) < 5:
        return _result("news.freshness", "News feeds freshness", "News", "warning",
                       f"Only {len(fresh_sources)} RSS sources have articles in the last 36 hours.", evidence,
                       "Remove dead feeds or repair their parsers.")
    return _result("news.freshness", "News feeds freshness", "News", "ok",
                   f"{len(fresh_sources)} RSS sources and MoneyControl are fresh.", evidence)


def _check_ticker_endpoints() -> dict[str, Any]:
    from app.services import momentum, returns
    from app.services.indicators import get_indicators
    from app.services.ticker_warehouse import get_latest_candle

    errors: dict[str, str] = {}
    data: dict[str, Any] = {}
    for name, fn in (
        ("latest_candle", lambda: get_latest_candle("RELIANCE")),
        ("returns", lambda: returns.get_returns("RELIANCE")),
        ("streaks", lambda: returns.get_streak_tracking("RELIANCE")),
        ("indicators", lambda: get_indicators("RELIANCE")),
        ("momentum", lambda: momentum.get_momentum_score("RELIANCE")),
    ):
        try:
            data[name] = fn()
        except Exception as exc:
            errors[name] = f"{type(exc).__name__}: {exc}"
    evidence = {"errors": errors, "symbol": "RELIANCE"}
    if errors:
        return _result("api.ticker", "Ticker endpoints", "API", "critical",
                       f"{len(errors)} ticker services failed: {', '.join(errors)}", evidence,
                       "Inspect the failing service and rerun pytest.")
    return _result("api.ticker", "Ticker endpoints", "API", "ok",
                   "Latest candle, returns, streaks, indicators and momentum respond.", evidence)


CHECKS: list[tuple[str, str, str, Callable[[], Awaitable[dict[str, Any]] | dict[str, Any]]]] = [
    ("data.daily_freshness", "Daily candles freshness", "Data", _check_daily_freshness),
    ("data.scores", "Scores and momentum freshness", "Data", _check_scores),
    ("data.breakouts", "Breakout snapshots", "Data", _check_breakouts),
    ("data.intraday", "Intraday 1h freshness", "Data", _check_intraday),
    ("scraper.iinvest", "iinvest data API", "Scrapers", _check_iinvest),
    ("scraper.screener_trades", "Screener trades", "Scrapers", _check_screener_trades),
    ("scraper.corporate_filings", "Corporate filings", "Scrapers", _check_corporate_filings),
    ("news.freshness", "News feeds freshness", "News", _check_news),
    ("api.ticker", "Ticker endpoints", "API", _check_ticker_endpoints),
]


async def run_all_watchdogs() -> dict[str, Any]:
    """Run every watchdog check with timeout and exception isolation."""
    global _last_results, _last_run
    async with _watchdog_lock:
        started = time.perf_counter()
        results: list[dict[str, Any]] = []
        for check_id, title, category, fn in CHECKS:
            t0 = time.perf_counter()
            try:
                value = fn()
                if asyncio.iscoroutine(value) or isinstance(value, Awaitable):
                    result = await asyncio.wait_for(value, timeout=CHECK_TIMEOUT_SECONDS)
                else:
                    result = value
                if not isinstance(result, dict):
                    raise ValueError("check returned no result")
            except asyncio.TimeoutError:
                result = _result(check_id, title, category, "critical",
                                 "Check timed out.", {"timeout_s": CHECK_TIMEOUT_SECONDS})
            except Exception as exc:
                logger.exception("watchdog %s failed", check_id)
                result = _result(check_id, title, category, "critical",
                                 f"Check raised {type(exc).__name__}: {exc}",
                                 {"error": str(exc)[:300]})
            result["duration_ms"] = round((time.perf_counter() - t0) * 1000, 1)
            result.setdefault("checked_at", datetime.now(timezone.utc).isoformat())
            results.append(result)

        counts = {s: sum(1 for r in results if r["status"] == s) for s in ("ok", "warning", "critical")}
        overall = "critical" if counts["critical"] else ("warning" if counts["warning"] else "ok")
        run = {
            "overall_status": overall,
            "counts": counts,
            "total": len(results),
            "last_run": datetime.now(timezone.utc).isoformat(),
            "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            "results": results,
        }
        _last_results = results
        _last_run = run
        _history.append({
            "last_run": run["last_run"],
            "overall_status": overall,
            "counts": counts,
            "duration_ms": run["duration_ms"],
            "failed": [
                {"id": r["id"], "status": r["status"], "summary": r["summary"]}
                for r in results if r["status"] != "ok"
            ],
        })
        del _history[:-20]
        try:
            from app.services.persistent_cache import set_cached_json
            await set_cached_json("watchdogs:latest", run, ttl_hours=24)
        except Exception:
            pass
        return run


def get_latest_watchdogs() -> dict[str, Any]:
    if _last_run is not None:
        return _last_run
    return {
        "overall_status": "unknown",
        "counts": {"ok": 0, "warning": 0, "critical": 0},
        "total": len(CHECKS),
        "last_run": None,
        "duration_ms": None,
        "results": [],
        "message": "Watchdogs have not run yet.",
    }


def get_watchdog_history() -> list[dict[str, Any]]:
    return list(_history)


async def load_cached_watchdogs() -> None:
    """Load the last persisted run after a restart, when available."""
    global _last_run
    if _last_run is not None:
        return
    try:
        from app.services.persistent_cache import get_cached_json
        cached = await get_cached_json("watchdogs:latest")
        if isinstance(cached, dict) and "results" in cached:
            _last_run = cached
    except Exception:
        pass
