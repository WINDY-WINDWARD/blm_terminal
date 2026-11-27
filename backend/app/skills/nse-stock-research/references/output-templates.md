# Output Templates

Use these shapes as a starting point. Keep the sections, change the content. Stay under 500 words
unless the user asks for a full report.

## Single stock

```
**<SYMBOL> — <one-line takeaway>**

| Metric | Value |
|---|---|
| LTP / day change | ... |
| 52-week range | ... |
| Returns 1W / 1M / 1Y | ... |
| P/E, ROE, ROCE | ... |
| Debt / equity, pledge | ... |

**Fundamentals.** Two or three sentences on quality, growth, and valuation against fair value.

**Catalysts and risks.** Bullets. Each bullet names the source and the date.

**Verdict.** BUY / HOLD / AVOID. Give the trigger that flips the call.

*Sources: company_fdm, get_symbol_data, screener_trades*
```

## Comparison

```
**<A> versus <B> — <which one and why>**

| Metric | A | B |
|---|---|---|
| LTP | ... | ... |
| P/E | ... | ... |
| ROCE | ... | ... |
| Revenue growth YoY | ... | ... |
| 1Y return | ... | ... |
| Debt / equity | ... | ... |

**Deciding metric.** Name the single metric that separates the two and explain why it matters
for this sector.

*Sources: get_symbol_data, company_fdm, get_change_ranges*
```

## Screen result

```
**<Filter as plain English> — <count> matches**

| Symbol | Close | Change | RSI | Sector |
|---|---|---|---|---|
| ... | ... | ... | ... | ... |

**Read.** Two or three sentences on what the matches share.

**Loosen or tighten.** Name the one filter to change if the list is too short or too long.

*Sources: run_tql_screener*
```

## Market pulse

```
**<Theme> drives today's tape**

- <Theme 1>: two bullets with numbers.
- <Theme 2>: two bullets with numbers.

**FII/DII.** Net cash figure and the direction against the previous session.

*Sources: get_top_gainers, get_volume_gainers, get_market_fii_dii_activity*
```

## Portfolio review

```
**Portfolio — <one-line health read>**

| Symbol | Qty | Avg | LTP | P&L % | Note |
|---|---|---|---|---|---|
| ... | ... | ... | ... | ... | ... |

**Concentration.** Largest position as a percent of the book.

**Actions.** Only what the user asked for. No unrequested trades.

*Sources: get_positions, get_symbol_data, get_change_ranges*
```

## Missing data

When a source is unavailable, use one sentence in place of the section:

```
Screener.in data is unavailable (no browser session). Quality metrics use NSE ratios only.
```

Never leave a section empty without a reason, and never invent a number to fill it.
