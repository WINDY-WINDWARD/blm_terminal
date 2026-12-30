# BLM Data Correctness Audit

Use this skill to verify that the installed BLM Terminal serves accurate live data.
It covers live NSE quotes, stored daily candles, derived ticker endpoints, news, scrapers, WebSockets, background jobs, and Watchdogs.
Run this audit after every release, after scraper changes, and whenever the Jobs page shows a failing Watchdog.

## Core rules

1. Compare every market number against an independent source. Never trust a BLM endpoint against another BLM endpoint.
2. Treat stored daily candles as suspect until they match the official NSE bhavcopy for the session date.
3. Test the installed app through the Next.js proxy. The backend rejects direct API calls without the launcher token.
4. Use read-only SQLite connections (`mode=ro`) for evidence. Do not write to `data.db` during an audit.
5. Never read, print, or copy secret files. This includes `.env*`, `ota-key-offline-DO-NOT-COMMIT.json`, `provider_vault.enc`, and API keys.
6. Report exact endpoint, status code, response values, expected values, and source for every failure.
7. Use ASD-STE100 style in the final report. Keep sentences short. Use active voice.

## 1. Locate the running instance

Find the dynamic ports in the Electron log:

```bash
grep -E "Backend ephemeral port|Next.js ephemeral port" \
  "C:/Users/karth/AppData/Roaming/blm_terminal/logs/electron.log" | tail -2
```

- Backend port is usually `4747`. Check `http://127.0.0.1:4747/health`.
- Next.js port is dynamic. Set `B=http://127.0.0.1:<next_port>/api/py`.
- All backend paths below are relative to `$B`.
- Backend log: `C:/Users/karth/AppData/Roaming/blm_terminal/logs/backend.log`.
- App database: `C:/Users/karth/AppData/Roaming/blm_terminal/data.db`.
- Do not call backend `/api/*` directly. The Next catch-all proxy injects the launcher token.

## 2. Live quote correctness

Call the live NSE quote endpoint:

```bash
curl -s "$B/market/symbol-data/RELIANCE"
```

Key fields:

- `equityResponse[0].metaData`: `open`, `dayHigh`, `dayLow`, `closePrice`, `previousClose`, `pChange`
- `equityResponse[0].tradeInfo`: `lastPrice`, `totalTradedVolume`
- `lastUpdateTime`

Batch-test at least these 15 symbols:

`RELIANCE TCS HDFCBANK INFY ICICIBANK SBIN BHARTIARTL ITC LT HINDUNILVR AXISBANK KOTAKBANK MARUTI SUNPHARMA TITAN WIPRO`

Independent reference for NSE prices:

```text
https://query1.finance.yahoo.com/v8/finance/chart/{SYMBOL}.NS?range=5d&interval=1d
```

Send a browser-like User-Agent. Compare open, high, low, close, and previous close.
Pass tolerance is `<= 0.05` INR for prices.
Volume should be within `0.5%` of Yahoo or match NSE bhavcopy exactly.
Yahoo volume can differ slightly from NSE. Use bhavcopy as the final authority.
Treat blank or renamed symbols carefully. `TATAMOTORS` failed on both sources in the Dec 2026 audit because the symbol changed.

## 3. Daily candle correctness

Check the stored latest candle and the derived endpoints:

```bash
curl -s "$B/ticker/ohlcv/RELIANCE/latest"
curl -s "$B/ticker/ohlcv/RELIANCE"
curl -s "$B/ticker/indicators/RELIANCE"
curl -s "$B/ticker/returns/RELIANCE"
curl -s "$B/ticker/position/52w/RELIANCE"
curl -s "$B/ticker/status"
```

Failure signs:

- Latest candle `close` differs from the live quote close after 15:35 IST.
- Latest candle `open` equals the previous close while live open differs.
- Latest candle `volume` is a frozen intraday value.
- `ticker/indicators`, `ticker/returns`, or `ticker/position/52w` use the bad candle close.
- `source` is `nse_charting` with partial intraday values.
- One large group of symbols stops at an older date.

Fetch official NSE bhavcopy for the session date (`DD-MM-YYYY`):

```python
import nsepython
df = nsepython.get_bhavcopy("30-12-2026")
df.columns = df.columns.str.strip()
for c in df.columns:
    if df[c].dtype == object:
        df[c] = df[c].str.strip()
```

Important bhavcopy facts:

- NSE cells have leading spaces in both columns and values. Strip `SYMBOL` and `SERIES`.
- Filter `SERIES == "EQ"`. A normal session has about 2,800 EQ rows.
- `TURNOVER_LACS` is in lakhs. Multiply by `100000` to store rupee value.
- Check `source == "bhavcopy"` for today's rows in the DB.
- Compare `open`, `high`, `low`, `close`, `volume` exactly.
- A symbol present in bhavcopy must not remain on an older `nse_charting` row.

Check the database read-only:

```python
import sqlite3
con = sqlite3.connect("file:C:/Users/karth/AppData/Roaming/blm_terminal/data.db?mode=ro", uri=True)
con.execute("select date,open,high,low,close,volume,value,source from ticker_daily where symbol='RELIANCE' order by date desc limit 3").fetchall()
con.execute("select count(*) from ticker_daily where date='2026-12-30' and source='bhavcopy'").fetchone()
con.execute("select count(*) from ticker_daily where symbol like ' %'").fetchone()
```

Pass criteria:

- Latest stored session matches bhavcopy for RELIANCE, TCS, HDFCBANK, INFY, SBIN, ITC and spot-checked symbols.
- `ticker/ohlcv/{symbol}/latest` matches DB and bhavcopy.
- `ticker/indicators/{symbol}` close equals the final close.
- `ticker/returns/{symbol}` 1-day return uses final close.
- `ticker/status` shows high current coverage. `27800` is healthy. `backfill_pending` should trend down.

Daily candle pitfalls found in Dec 2026:

- Startup backfill ran during market hours and wrote frozen intraday snapshots as daily candles.
- The startup pipeline blocked indicators, scores, breakouts, and snapshots for days.
- `get_last_trading_day()` must not count today before the `15:35 IST` final cutoff.
- Backfill and bhavcopy both must skip or reject today's unfinished candle.
- `ticker_daily_update` must always re-fetch today's official bhavcopy after the cutoff even when row counts look full.
- Do not treat row count alone as completeness. Require official `bhavcopy` source rows.

## 4. Ticker endpoint checks

Test these, expecting HTTP 200 and sensible values:

- `/ticker/streaks/RELIANCE`
- `/ticker/momentum-score/RELIANCE` (must respond in under 2 seconds)
- `/ticker/intraday/RELIANCE?interval=5m`, `1h`, `W`
- `/market/change-ranges/RELIANCE`
- `/market/52week-high`, `/market/52week-low`, `/market/volume-gainers`
- `/ticker/screener`
- `/stockuniverse?search=RELIANCE`

Common failure signatures and causes:

- `500` in `/ticker/streaks`: mix of `date` and `datetime` in day subtraction.
- `504` after 60 seconds in `/ticker/momentum-score`: per-symbol DB queries and O(N²) percentile ranks. Read precomputed `ticker_scores` instead.
- `is_stale=false` with wrong close: staleness checked only the date, not candle finality.
- Intraday `400`: interval must be one of `1m, 5m, 15m, 30m, 1h, W, M`.
- Intraday `404`: no NSE charting scripcode exists for the symbol.
- Intraday `503`: NSE charting upstream failed. Retry later. Do not accept `200` with an empty list for a live 5m request.

## 5. Market, valuation, and fundamental checks

Run these live endpoints:

- `/market/symbol-data/RELIANCE`
- `/markets/symbol-data?symbol=RELIANCE`
- `/market/change-ranges/RELIANCE`
- `/markets/change-ranges?symbol=RELIANCE&symbol=TCS` (batch needs repeatable `symbol` query params)
- `/markets/fiidii` (FII/DII must have latest trade date)
- `/market/top-gainers?category=allSec`, `/market/top-losers`, `/market/52week-high`, `/market/52week-low`, `/market/volume-gainers`
- `/market/largedeal-snapshot`
- `/market/bulk-deals/RELIANCE`, `/market/block-deals/RELIANCE`
- `/market/high-short-interest`
- `/market/movers-categories`, `/markets/industries`
- `/event-calendar`, `/event-calendar/past`
- `/announcements` (RSS XML must have a fresh `lastBuildDate`)
- `/corporatefilings/RELIANCE` (pipe CSV must include the current year's quarters)
- `/valuation/RELIANCE` (`cmp` must equal live NSE price and `cmp_source` must be `nse_live`)
- `/tradingview/fundamentals/RELIANCE`
- `/morningstar/fairvalue/RELIANCE`
- `/screener/company/RELIANCE`
- `/screener/quarterly/RELIANCE`

Notes:

- `/market/fiidii` is the wrong path. The route lives under `/markets/fiidii`.
- Screener's own page price can lag NSE. Valuation must override it with the live NSE quote.
- Corporate filings must expose current-quarter columns. The old `nsepython` path returned only 2023-2024 columns.

## 6. News checks

1. Global news:
   - `/news/global?limit=10`
   - `/news/sources`
   - `/news/all?limit=10`
2. RSS source filtering:
   - `/news/all?limit=5&sources=et-markets`
   - `/news/all?limit=5&sources=livemint`
   - `/news/all?limit=5&sources=cnbc-finance`
   - `/news/all?limit=5&sources=bloomberg-mkts`
3. Company news:
   - `/news/company/RELIANCE?refresh=true&days=7&limit=5`
   - Check `source_used` and article dates.
   - If iinvest works, fresh iinvest articles must appear.
   - If iinvest fails, check the MoneyControl fallback and its label.

News source rules:

- Remove feeds that are frozen at an old date or return 403/429.
- In Dec 2026 these feeds were dead: `wsj-markets`, `moneycontrol` RSS, `coindesk`, `finextra`, `nikkei-asia`.
- MoneyControl global crawler (`moneycontrol_global`) remains the fresh MoneyControl source.
- Do not allow zero-item RSS parsing silently. Treat missing dates or zero items as a source failure.
- `publish_date` is the article field. `published_at` is not the DB field.

iinvest checks:

- `/iinvest/health` must show `healthy=true`, `reachable=true`, `last_http_status=200`, and a live token.
- `/iinvest/announcements/RELIANCE` must return records.
- `/iinvest/overview/RELIANCE` and `/iinvest/all/RELIANCE` must not return section errors.
- Never trust health based only on JWT expiry. Probe the data API.

iinvest Akamai facts from Dec 2026:

- Direct `httpx` requests to `data.cogencis.com` can return Akamai HTTP 403 HTML.
- Playwright `fetch()` from the page failed with a CORS NetworkError.
- `XMLHttpRequest` executed inside the consent-gated Camoufox page on `https://iinvest.cogencis.com/` succeeded.
- The client tries direct HTTP first. On 403 it switches to the warm browser transport.
- Keep the browser transport behind Advanced Extraction consent.
- If health is false, read `last_error`, `last_http_status`, and the backend log.

## 7. Scraper checks

### Screener trades

Call `/screener/trades/RELIANCE`.

- Screener redirects anonymous users to `/register/` with HTTP 200.
- Do not accept empty lists from a login wall.
- Expected behavior without an authenticated Screener session is an explicit HTTP 503 error.
- Never cache empty trade results for 24 hours.
- NSE bulk/block deal endpoints are working alternatives.

### Corporate filings

- CSV header must include quarters from the current year.
- Source is Screener quarterly results.
- Old cached CSV without the current year must refresh.

### Breakouts

- Check `/breakouts/repeated` and `breakout_snapshots` latest `snapshot_date`.
- Snapshots must equal the latest trading session date.
- Post-market pipeline runs must capture snapshots even when market-closed alert scans are skipped.

## 8. WebSocket checks

Use Node 22 global `WebSocket` or the browser client. Do not use an old `ws` package for the test.

Market socket: `ws://127.0.0.1:<next_port>/ws/market`

- On open: `{"type":"connected"}`
- Send `{"action":"ping","request_id":1}` -> `pong`
- Send `{"action":"get_symbol_data","request_id":2,"symbols":["RELIANCE","TCS"]}` -> `symbol_data_partial` messages with live LTP/high/low/change, then `symbol_data_complete`
- Send `{"action":"get_change_ranges","request_id":3,"symbols":["RELIANCE"]}` -> `change_ranges_partial`, then `complete`
- There is no `subscribe` action. Unknown actions return an error.

News socket: `ws://127.0.0.1:<next_port>/ws/news`

- On open: `{"type":"connected","message":"News WebSocket connected"}`
- Send `{"action":"ping"}` -> `pong`
- Send `{"action":"get_recent","limit":2}` -> `recent_articles` with fresh articles.

Compare WebSocket LTP and change values against REST live quotes.

## 9. Pipeline, jobs, and Watchdogs

Check `/ticker/status`:

- `last_trading_day`, `latest_date`, `symbols_current`, `symbols_stale`, `backfill_pending`, `intraday_stats`.
- Watchlist 1h intraday coverage must be current for the latest completed session.

Read job state from DB read-only:

```sql
select job_key,status,progress_percent,progress_message from jobs where job_key like 'job.%';
```

Or call admin-protected `/api/jobs` after login.

Check the Watchdogs cache in `api_cache` key `watchdogs:latest`:

```python
import sqlite3, json
con = sqlite3.connect("file:C:/Users/karth/AppData/Roaming/blm_terminal/data.db?mode=ro", uri=True)
payload = json.loads(con.execute("select payload from api_cache where key='watchdogs:latest'").fetchone()[0])
print(payload["overall_status"], payload["counts"])
for r in payload["results"]:
    print(r["id"], r["status"], r["summary"])
```

Expected Watchdog checks:

- `data.daily_freshness`
- `data.scores`
- `data.breakouts`
- `data.intraday`
- `scraper.iinvest`
- `scraper.screener_trades`
- `scraper.corporate_filings`
- `news.freshness`
- `api.ticker`

Watchdogs run every 5 minutes and store the latest run in `api_cache`.
Admin API routes: `GET /api/jobs/watchdogs`, `POST /api/jobs/watchdogs/run`, `GET /api/jobs/watchdogs/history`.
The Jobs page has a Watchdogs tab, critical banner, run-now button, and expandable evidence.
A critical Watchdog is a finding, not a reason to ignore the check. Confirm it independently.

## 10. Build and installed-app verification

When testing a new build:

1. Use `npm run build:desktop` only. Never use the fast build for a release.
2. Stop `BLM Terminal.exe` and `blm-backend.exe` before uninstall or install.
3. Run the installer silently with `/S`.
4. Hash-compare built and installed `blm-backend.exe`.
5. Launch the app and wait for the backend and Next ports in `electron.log`.
6. Re-run the API, DB, news, iinvest, and Watchdog checks above.

Worktree notes:

- Turbopack does not accept a `node_modules` junction outside the worktree root. Use a real `npm ci` in the worktree when building.
- PyInstaller needs the local `vendor/cliproxyapi/runtime/cliproxyapi.exe` sidecar file. Copy it from the main checkout if the ignored file is absent.
- Do not print or copy secret keys during build, sign, or release steps.

## 11. Final report format

Report in this order:

1. **Verdict**: accurate, degraded, or broken.
2. **Live quotes**: symbols tested, max delta, and source.
3. **Daily candles**: symbols compared with bhavcopy, latest source, coverage.
4. **Derived endpoints**: indicators, returns, 52w, streaks, momentum, valuation.
5. **News and scrapers**: source, latest publish time, status.
6. **iinvest**: health, real endpoint status, count of records.
7. **Watchdogs**: overall status, counts, failing check IDs.
8. **Failures**: endpoint, observed value, expected value, evidence path.
9. **Fixes verified** or **next actions**.

Always state the exact commands run and pass/fail counts. Do not say an endpoint works without a live response or DB evidence.

## 12. Dec 2026 regression baseline

Use these as expected values to catch regressions in future sessions:

- RELIANCE 2026-12-30 NSE bhavcopy: open `1223.0`, high `1231.9`, low `1201.0`, close `1220.7`, volume `20770317`.
- TCS 2026-12-30: open `2483.1`, high `2512.0`, low `2432.4`, close `2432.4`, volume `2120474`.
- HDFCBANK 2026-12-30: close `831.8`, volume `23825125`.
- RELIANCE iinvest announcements: 693 total records across 35 pages.
- RELIANCE iinvest news: about 77,754 records in Dec 2026.
- RELIANCE corporate filings CSV includes `Sep 2026` sales `330,601`.
- `momentum-score/RELIANCE` returned in `0.06s` with precomputed scores.
- `screener/trades/RELIANCE` returned HTTP 503 with a clear login-required message.
- `iinvest/health` returned HTTP 200 with `last_http_status=200` after the warm-browser fallback.
