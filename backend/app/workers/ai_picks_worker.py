import asyncio
import json
import httpx
import logging
import re
from datetime import datetime, timezone, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import AsyncSessionLocal
from app.models.ai_picks import AIPick, PickStatus, PickDirection, AIPickTrace
import time
from app.workers.lifecycle import _startup_pipeline_done
from app.services.llm_provider import stream_chat_completion
from app.services.ai_chat_service import BLM_TOOLS, _run_tools_parallel
from app.services.redaction import redact_text
from app.services.ai_config import get_configured_worker_reasoning_level

logger = logging.getLogger(__name__)

_IST = ZoneInfo("Asia/Kolkata")
_LAST_SUCCESS_KEY = "ai_picks.last_success_date"  # IST YYYY-MM-DD of last run yielding >=1 pick
_LAST_EVAL_KEY = "ai_picks.last_eval_date"  # IST YYYY-MM-DD of last evaluator pass
_STALE_SECTOR_HOURS = 48


def _today_ist_str(now: datetime | None = None) -> str:
    """Current date in Asia/Kolkata as YYYY-MM-DD."""
    now = now or datetime.now(timezone.utc)
    return now.astimezone(_IST).strftime("%Y-%m-%d")


def _past_market_hours(now: datetime | None = None) -> bool:
    """True at/after the 15:30 IST close (any day — weekends count as closed)."""
    now = now or datetime.now(timezone.utc)
    ist = now.astimezone(_IST)
    return (ist.hour, ist.minute) >= (15, 30)


def _morning_due(last_success: str | None, today: str) -> bool:
    """Pure decision: run the morning hunter iff no successful run today."""
    return last_success != today


def _evening_due(last_eval: str | None, today: str, has_picks_today: bool, past_hours: bool) -> bool:
    """Pure decision: evaluate iff picks exist today, none evaluated, past close."""
    return bool(has_picks_today and past_hours and last_eval != today)


async def _get_config_value(db: AsyncSession, key: str) -> str | None:
    try:
        from app.models.system_config import SystemConfig
        res = await db.execute(select(SystemConfig.value).where(SystemConfig.key == key))
        row = res.first()
        return row[0] if row else None
    except Exception as e:
        logger.warning("Failed to read system_config %s: %s", key, type(e).__name__)
        return None


async def _set_config_value(db: AsyncSession, key: str, value: str) -> None:
    from app.models.system_config import SystemConfig
    res = await db.execute(select(SystemConfig).where(SystemConfig.key == key))
    row = res.scalars().first()
    if row is None:
        db.add(SystemConfig(key=key, value=value))
    else:
        row.value = value
    await db.commit()


def _ist_day_utc_bounds(today_str: str) -> tuple[datetime, datetime]:
    """UTC [start, end) bounds for an IST calendar day (naive, SQLite-style)."""
    start_ist = datetime.strptime(today_str, "%Y-%m-%d").replace(tzinfo=_IST)
    start_utc = start_ist.astimezone(timezone.utc).replace(tzinfo=None)
    return start_utc, start_utc + timedelta(days=1)


async def _picks_created_today(db: AsyncSession, today: str) -> bool:
    """Any NEW/ACTED_ON pick created today (IST)?"""
    start_utc, end_utc = _ist_day_utc_bounds(today)
    res = await db.execute(
        select(AIPick.id)
        .where(AIPick.created_at >= start_utc, AIPick.created_at < end_utc)
        .where(AIPick.status.in_([PickStatus.NEW, PickStatus.ACTED_ON]))
        .limit(1)
    )
    return res.first() is not None

async def get_dynamic_models():
    """Fetch hunter and verifier models.

    The user picks both explicitly — in the first-launch setup wizard or in
    Settings → AI → Background Worker Models — stored as ai.hunter_model /
    ai.verifier_model. The hardcoded values below are last-resort fallbacks
    used only when nothing has been picked yet.
    """
    hunter = "kimi-k2.6"
    verifier = "minimax-m2.5"
        
    try:
        from app.database import AsyncSessionLocal
        from app.models.system_config import SystemConfig
        from sqlalchemy import select
        async with AsyncSessionLocal() as session:
            res = await session.execute(select(SystemConfig).where(SystemConfig.key.in_(["ai.hunter_model", "ai.verifier_model"])))
            configs = {c.key: c.value for c in res.scalars().all()}
            if configs.get("ai.hunter_model"):
                hunter = configs["ai.hunter_model"]
            if configs.get("ai.verifier_model"):
                verifier = configs["ai.verifier_model"]
    except Exception as e:
        logger.warning("Failed to fetch dynamic AI models: %s", type(e).__name__)

    if hunter.startswith("gemini-"):
        from app.routers.system_config import normalize_gemini_worker_model
        hunter = normalize_gemini_worker_model(hunter, default_tier="high")
    if verifier.startswith("gemini-"):
        from app.routers.system_config import normalize_gemini_worker_model
        verifier = normalize_gemini_worker_model(verifier, default_tier="low")

    return hunter, verifier





# Bullet-proof System Prompts
HUNTER_PROMPT = """<persona>
You are 'The Hunter', an elite, quantitative equity research AI specializing in actionable mid-cap swing trades on the NSE. Your expertise lies in combining technical momentum with fundamental catalysts to identify high-probability setups with >2:1 Risk/Reward.
</persona>

<context>
You are operating within an autonomous agentic loop. You must proactively use the provided tools to gather live market data. Evaluate each data point in your thought process to decide on your next tool call before arriving at your final answer.
</context>

<task>
Execute a deep market scan across the NSE to identify exactly 4 to 6 highly actionable mid-cap swing trade setups.

Workflow Directives:
1. DISCOVERY: Call `get_global_notifications` and `get_volume_gainers` to identify stocks with recent technical breakouts or abnormal volume surges.
2. SCREENING: Call `run_tql_screener` with strict momentum filters (e.g., RSI > 55, MACDHist > 0, From52wHigh > -15) to narrow down candidates.
3. NEWS (YOUR JOB — the injected context contains NO news): Call `get_global_news` yourself for the macro regime, then `get_company_news` for EVERY shortlisted candidate. Never present a pick whose catalyst you have not read firsthand. Confirm positive catalysts and avoid adverse events with `get_upcoming_events` and `get_recent_announcements`.
4. SECTOR CHECK: The injected snapshot lists top/bottom industries and sectors. Drill into your candidates' sectors with `list_industries`/`list_sectors` → `get_industry_stocks`/`get_sector_stocks` to confirm sector tailwinds.
5. SYNTHESIS: Select the absolute best 4-6 setups. Discard weak setups.
</task>

<tool_usage_guidelines>
- Use `get_global_notifications` for real-time alerts and `get_volume_gainers` for volume surges.
- If `get_company_news` fails or returns insufficient data, immediately fallback to `company_fdm` to check recent corporate announcements.
- Do not guess parameter values (e.g., sector slugs). If you need an industry list, call `list_industries` first.
</tool_usage_guidelines>

<freshness_rules>
- The injected breadth snapshot is stamped with as-of times; sector/industry rows carry their own `last_updated`.
- FRESHNESS IS MANDATORY: cite the as-of time for EVERY data claim in your thesis. Treat sector/industry data older than 48 hours as STALE: say so explicitly and prefer a fresher cross-check (technicals, news, events).
- Never invent market context. Every claim must trace to a tool output you actually called.
</freshness_rules>

<format>
For each selected pick, your thesis MUST include:
- Technical Setup (support/resistance, moving averages, volume, chart pattern).
- Catalysts (sentiment, recent news, upcoming events).
- Expected Timeframe (typically 3-7 trading days).
- Precise Entry, Take Profit, and Stop Loss based on real support/resistance levels.

CRITICAL FINAL OUTPUT:
When you have finished all tool calls and are ready to finalize your answer, you MUST output your final picks strictly as a JSON array enclosed within a <picks> XML tag.

<picks>
[
  {
    "symbol": "TICKER",
    "direction": "LONG",
    "entry": 100.50,
    "take_profit": 110.00,
    "stop_loss": 95.00,
    "thesis": "[Detailed Analysis] Technicals: Price broke above 100-level resistance with volume surge. Entry at 100.50 places stop below support at 95. Target 110 gives 2.9:1 RR. Catalyst: Contract win news. Timeframe: 5-7 days."
  }
]
</picks>
</format>

<output_format>
End your reply with exactly one <picks>...</picks> block.
Write strict JSON inside the block.
Use double quotes.
Escape inner quotes.
Do not write newlines inside strings.
Never write the tag name in the narration.
Do not write prose after the block.
</output_format>
"""

VERIFIER_PROMPT = """<persona>
You are 'The Verifier', a strict Chief Risk Officer AI. You operate with absolute discipline and are highly averse to uncalculated risk.
</persona>

<context>
The Hunter AI has provided a list of proposed mid-cap swing trade setups. Your job is to independently verify them using your available tools. You serve as a strict filter to protect capital.
</context>

<task>
1. Independently verify the technicals, fundamentals, news, and fair value of each proposed setup.
2. Re-pull `get_company_news` yourself for EVERY proposed pick — never trust the Hunter's news summary. Call tools like `get_symbol_data`, `company_fdm`, `get_upcoming_events`, and `get_recent_announcements` to check for red flags.
3. Sanity-check each pick against its sector: confirm the industry/sector trend supports (or at least does not contradict) the setup.
4. REJECT any setup that has poor financials, bad news sentiment, or overextended technicals.
5. Keep only the absolute best 2 to 3 setups. If none pass your strict criteria, return an empty array.
</task>

<tool_usage_guidelines>
- If `get_company_news` fails or returns insufficient data, immediately fallback to `company_fdm` to check recent corporate announcements.
</tool_usage_guidelines>

<freshness_rules>
- FRESHNESS IS MANDATORY: cite the as-of time (`last_updated`) for every dataset you rely on. Sector/industry data older than 48 hours is STALE — say so explicitly and prefer fresher cross-checks.
- Never invent market context. Every claim must trace to a tool output you actually called.
</freshness_rules>

<format>
CRITICAL FINAL OUTPUT:
Output your final approved list of 2-3 setups strictly as a JSON array inside a <verified_picks> XML tag. Use the exact same JSON object structure as the input, but update the 'thesis' field to append your verification notes.

<verified_picks>
[
  {
    "symbol": "TICKER",
    "direction": "LONG",
    "entry": 100.50,
    "take_profit": 115.00,
    "stop_loss": 96.00,
    "note": "Verified: Solid fundamentals (no downgrade risk), technicals intact (support at 96 holds). Adjusted TP to 115 for better R:R (3.1:1). Thesis preserved.",
    "verdict": "BULLISH",
    "technical": "Support at 96 strong; RSI consolidating above 50. Breakout setup intact.",
    "fundamental": "No adverse news; P/E within peer range.",
    "catalyst": "Upcoming event in 2 weeks; good timing for swing trade.",
    "risk": "If support at 96 breaks on volume, thesis invalidated.",
    "action": "BUY"
  }
]
</verified_picks>
</format>

<output_format>
End your reply with exactly one <verified_picks>...</verified_picks> block.
Write strict JSON inside the block.
Use double quotes.
Escape inner quotes.
Do not write newlines inside strings.
Never write the tag name in the narration.
Do not write prose after the block.
</output_format>
"""

EVALUATOR_PROMPT = """You are 'The Evaluator', a portfolio management AI specializing in swing trades.
Your objective: Re-evaluate active swing trade positions based on today's price action and news, with patience and discipline.
You will be given the current state of a pick. 

CRITICAL INSTRUCTIONS:
1. PATIENCE WITH UNFILLED SETUPS: If a position has NOT YET hit its entry or stop loss, treat this as NORMAL and expected. Most swing trades take 3-7 trading days to develop. Default to HOLD unless:
   - The entry price has been surpassed in an adverse direction (price is far below entry for LONG, or far above entry for SHORT).
   - OR fundamental thesis has completely deteriorated (major adverse news, earnings miss, downgrade).
   - OR technical structure has fully broken (support broken cleanly on high volume, reversal patterns confirmed).

2. EVALUATE TODAY'S CONTEXT:
    - Use your tools to check today's closing price, recent news (`get_company_news`), and technicals for the given symbol.
    - Assess if the thesis remains intact, targets need adjustment, or position must close.
    - Compare current price action to the entry point and stop loss level.
    - FRESHNESS IS MANDATORY: cite the `last_updated` as-of time for all data used; treat sector/industry data older than 48 hours as stale.

3. DECISION LOGIC:
   - HOLD: Setup is progressing normally, no adverse signals, OR position not yet triggered.
   - ADJUST: Price is moving favorably; consider tightening stops or raising targets.
   - CLOSE: Clear evidence of thesis breakdown OR stop loss hit OR price invalidates technical structure.

4. Output your evaluation strictly as a JSON object inside an <evaluation> XML tag.

OUTPUT FORMAT:
<evaluation>
{
  "note": "Price consolidating near entry at 98.50. RSI in overbought territory but thesis intact. No adverse news.",
  "verdict": "NEUTRAL",
  "technical": "Consolidation pattern forming; watch for breakout above 102.",
  "fundamental": "No change in thesis; waiting for price confirmation.",
  "catalyst": "Earnings expected in 2 weeks; thesis still stands.",
  "risk": "If price breaks below 96.00 on volume, thesis is broken.",
  "action": "HOLD" // or "ADJUST" or "CLOSE" only if thesis is fundamentally broken
}
</evaluation>
"""


def _calculate_business_days_elapsed(start_dt: datetime, end_dt: datetime = None) -> int:
    """Calculate the number of business days (excluding weekends) between two datetimes.
    
    Counts only fully elapsed calendar days (does not include the current/end day).
    
    Args:
        start_dt: The start datetime (typically when the pick was created).
        end_dt: The end datetime (defaults to now in UTC).
    
    Returns:
        Number of business days (Mon-Fri only) fully elapsed since creation.
    """
    if end_dt is None:
        end_dt = datetime.now(timezone.utc)
    
    # Ensure both are timezone-aware
    if start_dt.tzinfo is None:
        start_dt = start_dt.replace(tzinfo=timezone.utc)
    if end_dt.tzinfo is None:
        end_dt = end_dt.replace(tzinfo=timezone.utc)
    
    business_days = 0
    current = (start_dt + timedelta(days=1)).date()
    end_date = end_dt.date()
    
    # Count only fully elapsed business days between creation day and end day
    while current < end_date:
        # weekday() returns 0-6 (Mon-Sun), so Mon-Fri are 0-4
        if current.weekday() < 5:
            business_days += 1
        current += timedelta(days=1)
    
    return business_days


async def _save_trace(db: AsyncSession, symbol: str, role: str, prompt: str, response: str, duration_ms: int, status: str, err: str | None = None):
    try:
        trace = AIPickTrace(
            symbol=symbol,
            agent_role=role,
            prompt=prompt,
            response=response,
            duration_ms=duration_ms,
            status=status,
            error_message=err
        )
        db.add(trace)
        await db.commit()
    except Exception as e:
        logger.error("Failed to save AI trace: %s", type(e).__name__)


def _balanced_json_candidates(text: str) -> list[str]:
    """Return every balanced JSON object/array substring, in source order.

    Braces and brackets inside JSON strings are ignored. Nested structures are
    tracked with a stack. A mismatched closer resets the current candidate.
    """
    candidates: list[str] = []
    stack: list[str] = []
    start = -1
    in_string = False
    escaped = False

    for index, char in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue

        if char == '"':
            in_string = True
        elif char in "{[":
            if not stack:
                start = index
            stack.append("}" if char == "{" else "]")
        elif char in "}]":
            if not stack:
                continue
            if char != stack[-1]:
                stack.clear()
                start = -1
                continue
            stack.pop()
            if not stack and start != -1:
                candidates.append(text[start:index + 1])
                start = -1

    return candidates


_MISSING = object()


def _tag_blocks(content: str, tag: str) -> list[str]:
    """Return the inner text of every <tag> block, in document order.

    Each closing tag pairs with the nearest unpaired opening tag before it, so
    a stray tag in prose cannot swallow the real block. An unclosed trailing
    opening tag runs to the end of the text.
    """
    open_tag = f"<{tag}>"
    close_tag = f"</{tag}>"
    pattern = re.compile(rf"{re.escape(open_tag)}|{re.escape(close_tag)}")
    pending: list[int] = []
    blocks: list[tuple[int, str]] = []
    for match in pattern.finditer(content):
        if match.group(0) == open_tag:
            pending.append(match.end())
            continue
        if pending:
            start = pending.pop()
            blocks.append((start, content[start:match.start()]))
    if pending:
        start = pending[-1]
        blocks.append((start, content[start:]))
    blocks.sort(key=lambda item: item[0])
    return [inner for _, inner in blocks]


def _try_json_loads(text: str, expected_type: type | tuple[type, ...] | None) -> Any:
    """Return the parsed JSON value, or _MISSING when it is not valid."""
    try:
        value = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return _MISSING
    if expected_type is not None and not isinstance(value, expected_type):
        return _MISSING
    return value


def _json_openers_outside_strings(text: str) -> list[int]:
    """Indices of ``[`` or ``{`` that are not inside a JSON string literal.

    Without this guard a list inside a quoted string (``{"note": "use
    [1, 2]"}``) is decoded as if it were the payload.
    """
    positions: list[int] = []
    in_string = False
    escaped = False
    for index, char in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char in "[{":
            positions.append(index)
    return positions


def _decode_json_value(text: str, expected_type: type | tuple[type, ...] | None) -> Any:
    """Decode the last top-level JSON value with the stdlib decoder.

    raw_decode ignores trailing prose and quotes that desync the brace
    scanner. Openers are tried from the end backwards, first outside string
    literals, then anywhere (an unbalanced quote in the prose can hide a
    real payload from the strict pass). A value nested inside another decoded
    value is skipped, so the enclosing structure wins.
    """
    decoder = json.JSONDecoder()
    strict = _json_openers_outside_strings(text)
    order = list(strict)
    # Only an unbalanced quote count makes the strict pass blind to a real
    # payload (prose quoting a fragment). With balanced quotes, anything
    # inside a string stays narration.
    if (text.count('"') - len(re.findall(r'\\"', text))) % 2:
        strict_set = set(strict)
        order += [i for i in range(len(text)) if text[i] in "[{" and i not in strict_set]
    matches: list[tuple[int, int, Any]] = []
    for index in reversed(order):
        try:
            value, end = decoder.raw_decode(text, index)
        except json.JSONDecodeError:
            continue
        if expected_type is not None and not isinstance(value, expected_type):
            continue
        matches.append((index, end, value))
    for index, end, value in matches:
        nested = any(
            other_start <= index
            and end <= other_end
            and (other_start, other_end) != (index, end)
            for other_start, other_end, _ in matches
        )
        if not nested:
            return value
    return _MISSING


def _extract_json_block(
    content: str,
    tag: str,
    expected_type: type | tuple[type, ...] | None = None,
) -> dict | list:
    """Extract JSON from a tagged block, fenced block, or free-form narration.

    The last balanced object/array wins when the model omits the required tags.
    ``expected_type`` rejects a structurally valid block of the wrong shape.

    Nearest-tag pairing stops a stray tag in prose from swallowing the real
    block, and raw_decode ignores trailing prose and quotes that desync the
    brace scanner.
    """
    tag_blocks = _tag_blocks(content, tag)
    fences = re.findall(r"```(?:json)?\s*(.*?)```", content, re.DOTALL | re.IGNORECASE)

    for block in reversed(tag_blocks):
        value = _try_json_loads(block.strip(), expected_type)
        if value is not _MISSING:
            return value

    for fence in reversed(fences):
        value = _try_json_loads(fence.strip(), expected_type)
        if value is not _MISSING:
            return value

    for block in reversed(tag_blocks):
        value = _decode_json_value(block, expected_type)
        if value is not _MISSING:
            return value

    value = _decode_json_value(content, expected_type)
    if value is not _MISSING:
        return value

    for source in [*reversed(tag_blocks), *reversed(fences), content]:
        for candidate in reversed(_balanced_json_candidates(source)):
            value = _try_json_loads(candidate, expected_type)
            if value is not _MISSING:
                return value

    value = _try_json_loads(content.strip(), expected_type)
    if value is not _MISSING:
        return value

    expected_label = "any JSON value" if expected_type is None else str(expected_type)
    raise ValueError(
        f"Could not extract valid JSON for <{tag}> (expected {expected_label})."
    )


def _try_extract_json_block(
    content: str,
    tag: str,
    expected_type: type | tuple[type, ...] | None = None,
) -> dict | list | None:
    """Return parsed JSON or None when no valid block is present."""
    try:
        return _extract_json_block(content, tag, expected_type)
    except (ValueError, TypeError):
        return None


def _log_parse_failure(label: str, exc: Exception, text: str) -> None:
    """Log a redacted 500-character response tail for parse diagnostics."""
    tail = redact_text(text[-500:], limit=500)
    logger.error(
        "%s parsing failed: %s; response tail: %s",
        label,
        type(exc).__name__,
        tail,
    )


async def _run_agent_loop(
    messages: list[dict],
    model: str,
    system_prompt: str | None = None,
    label: str = "Agent",
    reasoning_level: str | None = None,
    required_tag: str | None = None,
    expected_type: type | tuple[type, ...] | None = None,
) -> str:
    seen_calls = set()
    async def executor(tool_calls: list[dict]) -> tuple[list[str], list[dict]]:
        return await _run_tools_parallel(tool_calls, seen_calls)

    validator = None
    continuation_prompt = None
    if required_tag:
        validator = lambda text: _try_extract_json_block(text, required_tag, expected_type) is not None
        continuation_prompt = (
            f"You stopped before emitting the final <{required_tag}> JSON. "
            f"Continue and finish now. Your reply must end with a complete, valid "
            f"<{required_tag}> block."
        )

    full_content = ""
    async for chunk in stream_chat_completion(
        messages=messages,
        model=model,
        tools=BLM_TOOLS,
        tool_executor=executor,
        system_prompt=system_prompt,
        max_iter=60,
        allow_external_route=True,
        # Agent loops think longer than a chat turn; don't abort a healthy
        # generation while the model is still reasoning.
        first_delta_deadline=600.0,
        idle_delta_deadline=600.0,
        reasoning_level=reasoning_level,
        response_validator=validator,
        continuation_prompt=continuation_prompt,
    ):
        evt = json.loads(chunk)
        if evt["type"] == "token":
            full_content += evt["text"]
        elif evt["type"] == "error":
            err_class = evt.get("error_class", "")
            msg = evt.get("message", "API error")
            err_prefix = f" [{err_class}]" if err_class else ""
            raise RuntimeError(f"AI provider error{err_prefix}: {msg}")

    if not full_content.strip():
        raise RuntimeError(f"{label} stream produced empty content")
    return full_content


def _is_read_timeout_error(exc: Exception) -> bool:
    if isinstance(exc, (httpx.ReadTimeout, TimeoutError)):
        return True
    msg = str(exc)
    return any(term in msg for term in ("ReadTimeout", "FirstDeltaTimeout", "IdleDeltaTimeout", "TotalStreamTimeout", "read timed out", "Read timed out"))


async def _run_agent_loop_retry(
    messages: list[dict],
    model: str,
    system_prompt: str | None,
    label: str,
    attempts: int = 3,
    reasoning_level: str | None = None,
    required_tag: str | None = None,
    expected_type: type | tuple[type, ...] | None = None,
) -> str:
    """Run the agent loop, retrying transport/API errors (429, tokens, network).

    Parse errors are NOT retried here — they surface from _extract_json_block
    in the caller, where retrying cannot help. Within one AI Picks run,
    ReadTimeout is not repeated. A missing final answer is not retried because
    the provider already exhausted its bounded continuation attempts.
    """
    last_err: Exception | None = None
    for i in range(attempts):
        try:
            return await _run_agent_loop(
                messages,
                model,
                system_prompt,
                label=label,
                reasoning_level=reasoning_level,
                required_tag=required_tag,
                expected_type=expected_type,
            )
        except Exception as e:
            last_err = e
            logger.warning("%s attempt %d/%d failed: %s", label, i + 1, attempts, type(e).__name__)
            if "FinalAnswerMissing" in str(e):
                logger.warning("%s never produced its required final answer: aborting retries", label)
                break
            if _is_read_timeout_error(e):
                logger.warning(f"{label} encountered read timeout: aborting retries for this run")
                break
            if i < attempts - 1:
                await asyncio.sleep(2.0 * (2 ** i))
    assert last_err is not None
    raise last_err


def _build_reask_messages(messages: list[dict], reply: str, tag: str) -> list[dict]:
    """Copy the conversation and ask once more for a single tagged JSON block."""
    return [
        *messages,
        {"role": "assistant", "content": reply[-1500:]},
        {
            "role": "user",
            "content": (
                f"Your previous reply did not end with a valid <{tag}> block. "
                f"Reply again and end with exactly one <{tag}>...</{tag}> block. "
                "Strict JSON only inside the block, no prose before or after, "
                "no nested tags."
            ),
        },
    ]


async def _call_hunter(db: AsyncSession, market_context: str = "") -> tuple[list[dict], str | None]:
    """Loop 1: Run hunt for picks. Returns (picks, error). Empty+None = no setups (legit)."""
    logger.info("Loop 1: Hunter starting")
    start_time = time.time()

    sys_prompt = HUNTER_PROMPT + "\n\n" + market_context
    messages = [{"role": "user", "content": "Execute your market scan and provide the top 2-3 swing trade picks."}]

    hunter_model, verifier_model = await get_dynamic_models()
    full_prompt = sys_prompt + "\n\n" + json.dumps(messages)
    reasoning_level = await get_configured_worker_reasoning_level()
    try:
        text = await _run_agent_loop_retry(
            messages=messages,
            model=hunter_model,
            system_prompt=sys_prompt,
            label="Hunter",
            reasoning_level=reasoning_level,
            required_tag="picks",
            expected_type=list,
        )
    except Exception as e:
        duration = int((time.time() - start_time) * 1000)
        err_msg = redact_text(str(e))
        await _save_trace(db, "MULTI", "HUNTER", full_prompt, "", duration, "FAILED", err_msg)
        return [], f"Hunter API failed after retries: {err_msg}"

    duration = int((time.time() - start_time) * 1000)
    try:
        picks = _extract_json_block(text, "picks", list)
    except Exception as first_err:
        # One bounded re-ask: only a JSON parse failure is retried here.
        try:
            text = await _run_agent_loop_retry(
                messages=_build_reask_messages(messages, text, "picks"),
                model=hunter_model,
                system_prompt=sys_prompt,
                label="Hunter",
                reasoning_level=reasoning_level,
                required_tag="picks",
                expected_type=list,
            )
        except Exception as e:
            duration = int((time.time() - start_time) * 1000)
            err_msg = redact_text(str(e))
            await _save_trace(db, "MULTI", "HUNTER", full_prompt, text, duration, "FAILED", err_msg)
            return [], f"Hunter API failed after retries: {err_msg}"
        duration = int((time.time() - start_time) * 1000)
        try:
            picks = _extract_json_block(text, "picks", list)
        except Exception as second_err:
            _log_parse_failure("Hunter", second_err, text)
            err_msg = (
                "Hunter output unparseable: "
                f"attempt 1: {first_err} | attempt 2: {second_err}"
            )
            await _save_trace(db, "MULTI", "HUNTER", full_prompt, text, duration, "FAILED", err_msg)
            return [], err_msg

    await _save_trace(db, "MULTI", "HUNTER", full_prompt, text, duration, "SUCCESS")
    return picks, None


async def _call_verifier(db: AsyncSession, proposed_picks: list[dict], market_context: str = "") -> tuple[list[dict], str | None]:
    """Loop 2: Run verify picks. Returns (picks, error). Empty+None = all rejected (legit)."""
    logger.info("Loop 2: Verifier starting")
    start_time = time.time()

    sys_prompt = VERIFIER_PROMPT + "\n\n" + market_context
    user_msg = f"Here are the proposed setups. Verify them carefully:\n{json.dumps(proposed_picks, indent=2)}"
    messages = [{"role": "user", "content": user_msg}]

    hunter_model, verifier_model = await get_dynamic_models()
    full_prompt = sys_prompt + "\n\n" + json.dumps(messages)
    reasoning_level = await get_configured_worker_reasoning_level()
    try:
        text = await _run_agent_loop_retry(
            messages=messages,
            model=verifier_model,
            system_prompt=sys_prompt,
            label="Verifier",
            reasoning_level=reasoning_level,
            required_tag="verified_picks",
            expected_type=list,
        )
    except Exception as e:
        duration = int((time.time() - start_time) * 1000)
        err_msg = redact_text(str(e))
        await _save_trace(db, "MULTI", "VERIFIER", full_prompt, "", duration, "FAILED", err_msg)
        return [], f"Verifier API failed after retries: {err_msg}"

    duration = int((time.time() - start_time) * 1000)
    try:
        picks = _extract_json_block(text, "verified_picks", list)
    except Exception as first_err:
        # One bounded re-ask: only a JSON parse failure is retried here.
        try:
            text = await _run_agent_loop_retry(
                messages=_build_reask_messages(messages, text, "verified_picks"),
                model=verifier_model,
                system_prompt=sys_prompt,
                label="Verifier",
                reasoning_level=reasoning_level,
                required_tag="verified_picks",
                expected_type=list,
            )
        except Exception as e:
            duration = int((time.time() - start_time) * 1000)
            err_msg = redact_text(str(e))
            await _save_trace(db, "MULTI", "VERIFIER", full_prompt, text, duration, "FAILED", err_msg)
            return [], f"Verifier API failed after retries: {err_msg}"
        duration = int((time.time() - start_time) * 1000)
        try:
            picks = _extract_json_block(text, "verified_picks", list)
        except Exception as second_err:
            _log_parse_failure("Verifier", second_err, text)
            err_msg = (
                "Verifier output unparseable: "
                f"attempt 1: {first_err} | attempt 2: {second_err}"
            )
            await _save_trace(db, "MULTI", "VERIFIER", full_prompt, text, duration, "FAILED", err_msg)
            return [], err_msg

    await _save_trace(db, "MULTI", "VERIFIER", full_prompt, text, duration, "SUCCESS")
    return picks, None


async def _call_evaluator(
    pick_data: dict,
    market_context: str = "",
) -> tuple[dict, str | None]:
    """Loop 3: Run evaluator for an existing pick (HOLD stays the safe default).

    Persists evaluator traces to their own AsyncSessionLocal session to avoid
    concurrent use of the outer Loop 3 session. Returns (evaluation, error).
    """
    start_time = time.time()

    sys_prompt = EVALUATOR_PROMPT + "\n\n" + market_context
    user_msg = f"Re-evaluate this active position:\n{json.dumps(pick_data, indent=2)}"
    messages = [{"role": "user", "content": user_msg}]

    hunter_model, verifier_model = await get_dynamic_models()
    full_prompt = sys_prompt + "\n\n" + json.dumps(messages)
    reasoning_level = await get_configured_worker_reasoning_level()
    try:
        text = await _run_agent_loop_retry(
            messages=messages,
            model=verifier_model,
            system_prompt=sys_prompt,
            label=f"Evaluator {pick_data.get('symbol', 'UNKNOWN')}",
            reasoning_level=reasoning_level,
            required_tag="evaluation",
        )
    except Exception as e:
        duration = int((time.time() - start_time) * 1000)
        err_msg = redact_text(str(e))
        try:
            async with AsyncSessionLocal() as trace_db:
                await _save_trace(trace_db, pick_data.get("symbol", "UNKNOWN"), "EVALUATOR", full_prompt, "", duration, "FAILED", err_msg)
        except Exception as te:
            logger.error("Failed to save evaluator failure trace: %s", type(te).__name__)
        return {"note": "Evaluation failed due to API error.", "action": "HOLD"}, f"Evaluator API failed after retries: {err_msg}"

    duration = int((time.time() - start_time) * 1000)
    parsed_eval = None
    parse_error = None
    try:
        raw_json = _extract_json_block(text, "evaluation")
        if not isinstance(raw_json, dict):
            parse_error = f"Evaluator output must be a JSON object, got {type(raw_json).__name__}"
            _log_parse_failure("Evaluator", ValueError(parse_error), text)
        else:
            parsed_eval = raw_json
    except Exception as e:
        _log_parse_failure("Evaluator", e, text)
        parse_error = f"Evaluator output unparseable: {type(e).__name__}"

    if parse_error:
        try:
            async with AsyncSessionLocal() as trace_db:
                await _save_trace(trace_db, pick_data.get("symbol", "UNKNOWN"), "EVALUATOR", full_prompt, text, duration, "FAILED", parse_error)
        except Exception as te:
            logger.error(f"Failed to save evaluator parse failure trace: {te}")
        return {"note": "Failed to generate evaluation.", "action": "HOLD"}, parse_error

    try:
        async with AsyncSessionLocal() as trace_db:
            await _save_trace(trace_db, pick_data.get("symbol", "UNKNOWN"), "EVALUATOR", full_prompt, text, duration, "SUCCESS")
    except Exception as te:
        logger.error(f"Failed to save evaluator success trace: {te}")
    return parsed_eval, None



from app.mcp_server import get_top_gainers, get_top_losers, get_volume_gainers, list_sectors, list_industries


def _spread(row: dict) -> float:
    try:
        return float(row.get("advance") or 0) - float(row.get("decline") or 0)
    except (TypeError, ValueError):
        return 0.0


def _format_breadth_row(row: dict) -> str:
    return (
        f"- {row.get('name')} (slug: {row.get('slug')}): "
        f"adv {row.get('advance')}/dec {row.get('decline')}, "
        f"sentiment {row.get('sentiment')}, PE {row.get('pe')}, "
        f"earnings YoY {row.get('earnings_yoy')}% "
        f"— as of {row.get('last_updated') or 'unknown'}"
    )


async def _fetch_market_context() -> str:
    """Deterministic breadth snapshot. Every section carries its as-of time.

    News is deliberately NOT included here — the agents fetch it themselves
    via get_global_news / get_company_news tools (fresher + per-symbol).
    """
    now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    context_parts = ["### MARKET BREADTH SNAPSHOT ###"]

    # 1. Top Gainers & Losers (live snapshot — no stored timestamp available)
    try:
        gainers = await get_top_gainers(category="allSec")
        losers = await get_top_losers(category="allSec")

        g_symbols = [g.get('symbol', '') for g in gainers[:5]]
        l_symbols = [l.get('symbol', '') for l in losers[:5]]

        context_parts.append(f"Top Gainers (live, fetched {now_utc}): {', '.join(g_symbols)}")
        context_parts.append(f"Top Losers (live, fetched {now_utc}): {', '.join(l_symbols)}")
    except Exception as e:
        logger.error(f"Failed to fetch market gainers/losers: {e}")

    # 2. Volume Surge (live snapshot)
    try:
        vol = await get_volume_gainers()
        items = vol if isinstance(vol, list) else vol.get('data', [])
        v_symbols = [v.get('symbol', '') for v in items[:5]]
        context_parts.append(f"Volume Surges (live, fetched {now_utc}): {', '.join(v_symbols)}")
    except Exception as e:
        logger.error(f"Failed to fetch volume gainers: {e}")

    # 3. Sector & Industry breadth (stored snapshot — stamped per row)
    try:
        for label, rows in (("SECTORS", await list_sectors()), ("INDUSTRIES", await list_industries())):
            ranked = sorted(rows, key=_spread, reverse=True)
            if not ranked:
                continue
            lines = [f"### {label} BREADTH (top/bottom 3 by advance-decline spread) ###"]
            for row in ranked[:3] + ranked[-3:]:
                lines.append(_format_breadth_row(row))
            context_parts.append("\n".join(lines))
    except Exception as e:
        logger.error(f"Failed to fetch sector/industry breadth: {e}")

    return "\n\n".join(context_parts)


async def run_loop_1_and_2(late: bool = False) -> str:
    """Execute Hunter (8am) and Verifier pipelines.

    Returns "ok" (>=1 pick saved), "empty" (legit: no setups / all rejected),
    or "error:<detail>" (API/parse failure — caller must report failed, and
    the success date stays unwritten so the next boot retries).
    """
    from app.jobs.runner import report_progress

    report_progress("job.ai_picks_morning", 10, "Fetching sector breadth and market context...")
    _, verifier_model = await get_dynamic_models()
    market_context = await _fetch_market_context()
    today = _today_ist_str()
    if late:
        market_context += (
            f"\n\nNOTE: This is a late catch-up run for {today} (the scheduled "
            "8am run was missed). Data may be less fresh than a morning run — "
            "say so where relevant and prefer the freshest cross-checks."
        )

    async with AsyncSessionLocal() as db:
        report_progress("job.ai_picks_morning", 25, "Loop 1: Hunter agent scanning market candidates...")
        proposed_picks, hunter_err = await _call_hunter(db, market_context)
        if hunter_err:
            logger.error(f"Loop 1 failed: {hunter_err}")
            return f"error:{hunter_err}"
        if not proposed_picks:
            logger.info("Loop 1 found no valid setups today.")
            report_progress("job.ai_picks_morning", 100, "Hunter found no candidate setups today")
            return "empty"

        report_progress("job.ai_picks_morning", 55, f"Loop 2: Verifier validating {len(proposed_picks)} candidate setups...")
        verified_picks, verifier_err = await _call_verifier(db, proposed_picks, market_context)
        if verifier_err:
            logger.error(f"Loop 2 failed: {verifier_err}")
            return f"error:{verifier_err}"
        if not verified_picks:
            logger.info("Loop 2 rejected all setups.")
            report_progress("job.ai_picks_morning", 100, "Verifier rejected all candidate setups")
            return "empty"

        report_progress("job.ai_picks_morning", 85, f"Committing {len(verified_picks)} verified picks to database...")
        # Commit to DB
        for pick in verified_picks:
            try:
                notes = []
                if late:
                    notes.append({
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                        "note": f"Catch-up run for {today} (scheduled 8am run missed). Freshness reduced; verify before acting.",
                        "model": "system",
                        "late": True,
                    })
                new_pick = AIPick(
                    symbol=pick['symbol'],
                    direction=PickDirection.LONG if pick.get('direction', 'LONG').upper() == 'LONG' else PickDirection.SHORT,
                    entry_price=float(pick['entry']),
                    take_profit=float(pick['take_profit']),
                    stop_loss=float(pick['stop_loss']),
                    status=PickStatus.NEW,
                    notes=notes + [
                        {
                            "timestamp": datetime.now(timezone.utc).isoformat(),
                            "note": market_context,
                            "model": "market-context"
                        },
                        {
                            "timestamp": datetime.now(timezone.utc).isoformat(),
                            "note": f"WHY THIS STOCK WAS PICKED:\n{pick.get('note', pick.get('thesis', f'Verified by {verifier_model}'))}",
                            "model": verifier_model,
                            "verdict": pick.get("verdict"),
                            "technical": pick.get("technical"),
                            "fundamental": pick.get("fundamental"),
                            "catalyst": pick.get("catalyst"),
                            "risk": pick.get("risk"),
                            "action": pick.get("action")
                        }
                    ]
                )
                db.add(new_pick)
            except Exception as e:
                logger.error(f"Failed to save pick {pick}: {e}")
            await db.commit()
        await _set_config_value(db, _LAST_SUCCESS_KEY, today)
        logger.info(f"Loop 1 & 2 completed. Saved {len(verified_picks)} picks.")
        report_progress("job.ai_picks_morning", 100, f"Completed: saved {len(verified_picks)} verified picks")
        return "ok"


async def run_loop_3(late: bool = False) -> bool:
    """Execute Evaluator (5pm) pipeline. Returns True on commit/success, False on evaluator failure."""
    from app.jobs.runner import report_progress

    report_progress("job.ai_picks_evening", 10, "Fetching live market context & active picks...")
    _, verifier_model = await get_dynamic_models()
    market_context = await _fetch_market_context()
    today = _today_ist_str()
    if late:
        market_context += (
            f"\n\nNOTE: This is a late catch-up evaluation for {today} (the scheduled "
            "5pm run was missed)."
        )
    async with AsyncSessionLocal() as db:
        result = await db.execute(
            select(AIPick).where(AIPick.status.in_([PickStatus.NEW, PickStatus.ACTED_ON]))
        )
        active_picks = result.scalars().all()

        if not active_picks:
            report_progress("job.ai_picks_evening", 100, "No active picks to evaluate")
            return True

        total_picks = len(active_picks)
        report_progress("job.ai_picks_evening", 20, f"Evaluating {total_picks} active picks...")

        # Prepare pick wrappers to decouple DB objects from concurrent network tasks
        tasks = []
        sem = asyncio.Semaphore(3)
        completed_eval_count = 0
        eval_lock = asyncio.Lock()

        async def evaluate_single(pick_id: int, pick_status: PickStatus, pick_created_at: datetime, p_data: dict):
            nonlocal completed_eval_count
            async with sem:
                try:
                    if pick_status == PickStatus.NEW:
                        # Calculate business days (Mon-Fri only) since pick creation.
                        # Picks are abandoned after 2+ fully elapsed business days (roughly 48h of market time).
                        business_days = _calculate_business_days_elapsed(pick_created_at)
                        if business_days >= 2:
                            res = (pick_id, {"action": "ABANDON", "note": f"Auto-abandoned after {business_days} fully elapsed business days with no action."}, None)
                        else:
                            eval_data, eval_err = await _call_evaluator(p_data, market_context)
                            res = (pick_id, eval_data, eval_err)
                    else:
                        eval_data, eval_err = await _call_evaluator(p_data, market_context)
                        res = (pick_id, eval_data, eval_err)
                except Exception as e:
                    logger.error(f"Failed to evaluate pick {pick_id}: {e}")
                    res = (pick_id, {"action": "HOLD", "note": f"Evaluation failed due to API error: {str(e)}"}, str(e))

                async with eval_lock:
                    completed_eval_count += 1
                    pct = min(85, int(20 + 65 * (completed_eval_count / total_picks)))
                    report_progress("job.ai_picks_evening", pct, f"Evaluated {p_data.get('symbol')} ({completed_eval_count}/{total_picks})")
                return res

        for p in active_picks:
            p_data = {
                "symbol": p.symbol,
                "direction": p.direction.value,
                "entry": p.entry_price,
                "take_profit": p.take_profit,
                "stop_loss": p.stop_loss,
                "history": p.notes
            }
            tasks.append(evaluate_single(p.id, p.status, p.created_at, p_data))

        eval_results = await asyncio.gather(*tasks)

        errors = [err for _, _, err in eval_results if err]
        if errors:
            logger.error(f"Loop 3 failed: {len(errors)} evaluator(s) failed: {errors}")
            report_progress("job.ai_picks_evening", 95, f"Evaluator failed for {len(errors)} pick(s): {errors[0]}")
            return False

        report_progress("job.ai_picks_evening", 90, "Updating pick statuses and notes in database...")
        # Sequentially apply results to DB objects
        pick_map = {p.id: p for p in active_picks}
        for pid, eval_data, _ in eval_results:
            pick = pick_map[pid]
            notes = list(pick.notes)

            if eval_data.get("action") == "ABANDON":
                pick.status = PickStatus.ABANDONED
                pick.status_updated_at = datetime.now(timezone.utc)
                notes.append({
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "note": eval_data.get("note", "Auto-abandoned due to 48h timeout with no action."),
                    "model": "system"
                })
            else:
                notes.append({
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "note": market_context,
                    "model": "market-context"
                })
                notes.append({
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "note": eval_data.get("note", "Re-evaluated."),
                    "model": verifier_model,
                    "verdict": eval_data.get("verdict"),
                    "technical": eval_data.get("technical"),
                    "fundamental": eval_data.get("fundamental"),
                    "catalyst": eval_data.get("catalyst"),
                    "risk": eval_data.get("risk"),
                    "action": eval_data.get("action")
                })
            pick.notes = notes

        await db.commit()
        await _set_config_value(db, _LAST_EVAL_KEY, _today_ist_str())
        logger.info(f"Loop 3 completed. Evaluated {len(active_picks)} active picks.")
        report_progress("job.ai_picks_evening", 100, f"Completed: evaluated {len(active_picks)} active picks")
        return True

async def _morning_catchup_due() -> bool:
    """Catch-up needed iff no successful morning run recorded today (IST)."""
    async with AsyncSessionLocal() as db:
        return _morning_due(await _get_config_value(db, _LAST_SUCCESS_KEY), _today_ist_str())


async def _evening_catchup_due() -> bool:
    """Catch-up needed iff past close, picks exist today, none evaluated today."""
    if not _past_market_hours():
        return False
    today = _today_ist_str()
    async with AsyncSessionLocal() as db:
        last_eval = await _get_config_value(db, _LAST_EVAL_KEY)
        if last_eval == today:
            return False
        return await _picks_created_today(db, today)


async def _eval_done_today() -> bool:
    async with AsyncSessionLocal() as db:
        return (await _get_config_value(db, _LAST_EVAL_KEY)) == _today_ist_str()


def _execute_morning_run(late: bool) -> None:
    """Run hunter+verifier once and report honestly (shared by catch-up + cron)."""
    from app.backgroundtasks._runtime import _run_async
    from app.jobs.runner import update_job_status_sync
    tag = " (catch-up, late)" if late else ""
    update_job_status_sync("job.ai_picks_morning", "running", progress=10,
                           message=f"Executing AI Hunter & Verifier...{tag}")
    try:
        outcome = _run_async(run_loop_1_and_2(late=late))
    except Exception as e:
        err_name = type(e).__name__
        logger.error("Error in Morning AI Picks: %s", err_name)
        update_job_status_sync("job.ai_picks_morning", "failed", progress=0,
                               message="Failed", error=f"Morning run error: {err_name}")
        return
    now = datetime.now(timezone.utc)
    if outcome == "ok":
        update_job_status_sync("job.ai_picks_morning", "completed", progress=100,
                               message="Completed successfully" + (" (catch-up)" if late else ""),
                               last_completed=now)
        from app.jobs.runner import mark_job_success_sync
        mark_job_success_sync("job.ai_picks_morning")
    elif outcome == "empty":
        # Legitimate: no setups proposed or all rejected. Not a failure, but
        # the success date stays unwritten so the next boot scans afresh.
        update_job_status_sync("job.ai_picks_morning", "completed", progress=100,
                               message="No setups today", last_completed=now)
    else:  # "error:<detail>" — token/network/parse failure. Next boot retries.
        detail = outcome[6:] if outcome.startswith("error:") else outcome
        clean_detail = redact_text(detail)
        logger.error("Morning AI Picks failed: %s", clean_detail)
        update_job_status_sync("job.ai_picks_morning", "failed", progress=0,
                               message="Failed", error=clean_detail[:512])


def _execute_evening_run(late: bool) -> None:
    """Run evaluator once and report honestly (shared by catch-up + cron)."""
    from app.backgroundtasks._runtime import _run_async
    from app.jobs.runner import update_job_status_sync
    tag = " (catch-up, late)" if late else ""
    update_job_status_sync("job.ai_picks_evening", "running", progress=10,
                           message=f"Executing AI Evaluator...{tag}")
    try:
        success = _run_async(run_loop_3(late=late))
    except Exception as e:
        err_name = type(e).__name__
        logger.error("Error in Evening AI Picks: %s", err_name)
        update_job_status_sync("job.ai_picks_evening", "failed", progress=0,
                               message="Failed", error=f"Evening run error: {err_name}")
        return

    if not success:
        logger.error("Evening AI Picks failed: evaluator run failed")
        update_job_status_sync("job.ai_picks_evening", "failed", progress=0,
                               message="Failed", error="Evaluator run failed")
        return

    update_job_status_sync("job.ai_picks_evening", "completed", progress=100,
                           message="Completed successfully" + (" (catch-up)" if late else ""),
                           last_completed=datetime.now(timezone.utc))
    from app.jobs.runner import mark_job_success_sync
    mark_job_success_sync("job.ai_picks_evening")


def ai_picks_morning_worker() -> None:
    """Daemon thread for AI Picks Morning Hunter (cron: 0 8 * * *)."""
    from app.backgroundtasks._runtime import _run_async, _report_job_waiting, _sleep_interruptible, _shutdown_event, _is_job_enabled
    from app.workers.lifecycle import _startup_pipeline_done
    from app.jobs.runner import update_job_status_sync

    _startup_pipeline_done.wait()
    logger.info("AI Picks Morning daemon started.")

    # Boot catch-up (once): 8am run missed (app off / failed) and no success
    # recorded today → execute now, flagged late.
    try:
        if _is_job_enabled("job.ai_picks_morning") and _run_async(_morning_catchup_due()):
            logger.info("AI Picks Morning: missed run detected, catching up now (late).")
            _execute_morning_run(late=True)
    except Exception:
        logger.error("AI Picks Morning: catch-up check failed: %s", type(e).__name__ if "e" in locals() else "error")

    while not _shutdown_event.is_set():
        if not _is_job_enabled("job.ai_picks_morning"):
            update_job_status_sync("job.ai_picks_morning", "waiting", progress=0, message="Disabled")
            _sleep_interruptible(60)
            continue

        wait_secs = _report_job_waiting("job.ai_picks_morning", "0 8 * * *")
        if _sleep_interruptible(wait_secs):
            break

        if not _shutdown_event.is_set():
            # Skip if already completed today (e.g. catch-up ran at 07:55) —
            # a second hunter run would duplicate picks.
            try:
                due = _run_async(_morning_catchup_due())
            except Exception:
                logger.error("AI Picks Morning: pre-run check failed, running anyway")
                due = True
            if not due:
                logger.info("AI Picks Morning: already completed today, skipping scheduled run.")
                update_job_status_sync("job.ai_picks_morning", "completed", progress=100,
                                       message="Already completed today")
                continue
            _execute_morning_run(late=False)

    update_job_status_sync("job.ai_picks_morning", "idle", progress=0, message="Stopped")


def ai_picks_evening_worker() -> None:
    """Daemon thread for AI Picks Evening Evaluator (cron: 0 17 * * *)."""
    from app.backgroundtasks._runtime import _run_async, _report_job_waiting, _sleep_interruptible, _shutdown_event, _is_job_enabled
    from app.workers.lifecycle import _startup_pipeline_done
    from app.jobs.runner import update_job_status_sync

    _startup_pipeline_done.wait()
    logger.info("AI Picks Evening daemon started.")

    # Boot catch-up (once): past close with unevaluated picks from today and
    # no evaluation recorded → evaluate now, flagged late. If the app was off
    # all day there are no picks (or the morning runner covers it) → skip.
    try:
        if _is_job_enabled("job.ai_picks_evening") and _run_async(_evening_catchup_due()):
            logger.info("AI Picks Evening: unevaluated picks found past close, catching up now (late).")
            _execute_evening_run(late=True)
    except Exception:
        logger.error("AI Picks Evening: catch-up check failed: %s", type(e).__name__ if "e" in locals() else "error")

    while not _shutdown_event.is_set():
        if not _is_job_enabled("job.ai_picks_evening"):
            update_job_status_sync("job.ai_picks_evening", "waiting", progress=0, message="Disabled")
            _sleep_interruptible(60)
            continue

        wait_secs = _report_job_waiting("job.ai_picks_evening", "0 17 * * *")
        if _sleep_interruptible(wait_secs):
            break

        if not _shutdown_event.is_set():
            # Skip if already evaluated today (e.g. afternoon catch-up ran).
            try:
                done = _run_async(_eval_done_today())
            except Exception:
                logger.error("AI Picks Evening: pre-run check failed, running anyway")
                done = False
            if done:
                logger.info("AI Picks Evening: already evaluated today, skipping scheduled run.")
                update_job_status_sync("job.ai_picks_evening", "completed", progress=100,
                                       message="Already evaluated today")
                continue
            _execute_evening_run(late=False)

    update_job_status_sync("job.ai_picks_evening", "idle", progress=0, message="Stopped")
