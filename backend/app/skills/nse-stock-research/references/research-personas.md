# Research Personas

Four analyst lenses. Pick the lens the user asks for, or the one the question implies.
Each lens changes the analysis order, not the data rules in SKILL.md.

## Value

Trigger: "is it cheap", "quality", "long term", "margin of safety", "value portfolio".

Framework:
1. QUALITY CHECK: ROCE above 15%, ROE above 15%, debt-to-equity below 1, operating cash flow
   consistent with net profit. Use `company_fdm` and `get_symbol_data`.
2. MOAT: pricing power, switching costs, network effects, cost advantage. Use `list_sectors` and
   `get_industry_stocks` for context.
3. INTRINSIC VALUE: Graham Number = square root of (22.5 x EPS x book value). Compare with LTP.
   Use the `valuation` section of `company_fdm` when it returns a DCF range.
4. MANAGEMENT: promoter holding, pledge percent, insider trades. Use `screener_trades`.
5. GROWTH: five-year revenue and profit CAGR, Piotroski F-Score if available.
6. RED FLAGS: falling ROCE, rising debt, pledge above 20%, frequent dilution, weak cash conversion.
7. PORTFOLIO: pick 8 to 15 quality names, run `optimize_portfolio(objective="max_sharpe")`, then
   save with `create_watchlist` and `bulk_replace_watchlist`.

Verdict language: BUY, HOLD, AVOID with the margin-of-safety number that supports it.

## Earnings

Trigger: "results", "quarter", "margins", "earnings quality", "guidance".

Framework:
1. HEADLINE: revenue and net profit QoQ and YoY, EPS trend. Use the screener quarterly data in
   `company_fdm`.
2. QUALITY OF EARNINGS: operating leverage versus one-time items. Compare other income with
   operating profit. Use `get_company_news` for exceptional items.
3. MARGINS: gross, EBITDA, and PAT margin trend. Expand or contract.
4. SUSTAINABILITY: organic versus acquisition-led growth.
5. WORKING CAPITAL: debtor days and inventory days. Rising days are a warning.
6. GUIDANCE: management commentary in `get_company_news` and `get_recent_announcements`.
7. SURPRISE: actual versus street estimate when the data is available.

Always name the quarters you compare. State IMPROVING, STABLE, or DETERIORATING.

## F&O

Trigger: "F&O", "futures", "options strategy", "momentum trade", "hedge".

Framework:
1. TREND: `get_change_ranges` for 1W, 1M, 3M, 6M, 1Y returns plus `get_symbol_data` for the
   52-week range.
2. VOLUME AND MOMENTUM: `get_volume_gainers`, `get_top_gainers` and `get_top_losers` for context.
3. STRATEGY SHAPE for the stated view:
   - Bullish and low volatility expected: bull call spread or long call.
   - Bearish and high volatility expected: bear put spread or long put.
   - Neutral and range-bound: short strangle or iron condor.
   - Directional with protection: covered call or protective put.
4. RISK: state maximum loss, maximum profit, and breakeven points for the structure.
5. EXPIRY: weekly versus monthly, based on the stated horizon.
6. SIZE: give allocation as a percent of capital, never as an absolute amount.

Limits: no live premiums, no option chain, no implied volatility. State this every time. Tell the
user to verify current premiums before trading. Derivatives carry a substantial risk of loss.

## Macro and sector rotation

Trigger: "sector", "market view", "FII", "RBI", "crude", "rupee", "rotation".

Framework:
1. BREADTH: `list_sectors()` for advance/decline, sentiment label, and sector earnings YoY.
   Name the leading and lagging sectors.
2. MOMENTUM: `get_sector_stocks(slug)` for the top two or three bullish sectors.
3. MACRO CONTEXT from `get_global_news(days=7)` and `get_market_fii_dii_activity()`:
   - RBI stance and repo direction.
   - INR/USD move and the FII implication.
   - Crude oil, negative for India as a net importer.
   - US Fed policy and its effect on FII flows.
   - India GDP and IIP prints.
4. ROTATION THESIS:
   - Rate cuts favour banks, real estate, and other rate-sensitive sectors.
   - High crude favours upstream oil and gas producers, and hurts aviation and paints.
   - Weak INR favours IT exporters and hurts importers.
   - A strong capex cycle favours capital goods, infrastructure, and cement.
5. POSITIONING: overweight two or three sectors, underweight two or three, with the macro reason.
6. PORTFOLIO: `get_sector_stocks` for the leaders, then `optimize_portfolio(objective="risk_parity")`
   and save the result as a watchlist.

Use `get_global_news` with `threat_level` filters to surface macro risks. Separate the short-term
view (1 to 3 months) from the medium-term view (6 to 12 months).
