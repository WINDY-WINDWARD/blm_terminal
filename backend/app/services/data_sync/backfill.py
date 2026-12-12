"""Ticker backfill sync core (audit C.1, A.4, A.13).

Extracted from ``app/backgroundtasks/_impl.py`` so the heavy
``_impl.py`` shrinks toward its target size.

Public function:
- ``_ticker_backfill_sync()`` — gap-aware OHLCV backfill for symbols
  whose warehouse rows are stale, processed in batches of 10 with an
  NSE session refresh every 50 symbols.

The checkpoint stores the last completed symbol, not the list index.
A symbol list can change between runs. Upserts are idempotent, so a
restart after a changed list is safe. A shutdown now leaves the job in
``paused`` state with the checkpoint in place. The job reports
``complete`` only when every batch ran.
"""
from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Optional

import time

from app.services import ticker_warehouse


logger = logging.getLogger(__name__)

CHECKPOINT_TASK = "ticker_backfill"
JOB_KEY = "job.ticker_backfill"


def _resume_index(symbols: list[str], last_symbol: Optional[str]) -> int:
    """Return the first index that still needs work.

    If the stored symbol is no longer in the list, start from zero.
    Every write is an upsert, so a full restart is safe.
    """
    if not last_symbol:
        return 0
    try:
        return symbols.index(last_symbol) + 1
    except ValueError:
        logger.info(
            "ticker_backfill_sync: checkpoint symbol %s is not in the current list, restarting",
            last_symbol,
        )
        return 0


def _ticker_backfill_sync() -> None:
    """Perform the ticker backfill synchronization.

    Processes up to 10 symbols concurrently using a thread pool. Each batch
    of 10 is submitted together; results are collected before moving to the
    next batch. One REQUEST_DELAY_SECONDS sleep is applied per batch (not per
    symbol) to stay within NSE rate limits while improving throughput ~10x.

    Symbols that the plan marks ``deep`` get a full-history fetch. The rest
    get the incremental fetch from two days before their newest stored row.
    """
    from app.backgroundtasks._runtime import _shutdown_event
    from app.jobs.runner import update_job_status_sync
    from app.services.checkpoint_service import (
        clear_checkpoint,
        get_checkpoint,
        set_checkpoint,
    )

    _BATCH_SIZE = 10

    plan = ticker_warehouse.get_backfill_plan()
    symbols = [sym for sym, _deep in plan]
    deep_by_symbol = dict(plan)
    last_symbol, _ = get_checkpoint(CHECKPOINT_TASK)
    resume_from = _resume_index(symbols, last_symbol)
    if resume_from > 0:
        logger.info(
            "ticker_backfill_sync: resuming after %s (%d / %d)",
            last_symbol,
            resume_from,
            len(symbols),
        )
        symbols = symbols[resume_from:]

    total = len(symbols)
    if total == 0:
        logger.info("ticker_backfill_sync: no symbols need backfill")
        clear_checkpoint(CHECKPOINT_TASK)
        update_job_status_sync(JOB_KEY, "idle", progress=100, message="All symbols up to date")
        return

    logger.info(
        "ticker_backfill_sync: %d symbols need backfill (batch_size=%d)",
        total,
        _BATCH_SIZE,
    )

    processed = 0
    completed = 0
    stopped = False
    for batch_start in range(0, total, _BATCH_SIZE):
        if _shutdown_event.is_set():
            stopped = True
            break

        batch = symbols[batch_start : batch_start + _BATCH_SIZE]

        # Refresh NSE session every 50 cumulative symbols
        if processed > 0 and (processed // 50) != ((processed - len(batch)) // 50):
            logger.info("ticker_backfill_sync: refreshing session after %d symbols", processed)
            ticker_warehouse._refresh_nse_session()

        progress = int((batch_start / total) * 100)
        update_job_status_sync(
            JOB_KEY,
            "running",
            progress=progress,
            message=(
                f"Backfilling {batch[0]}..{batch[-1]} "
                f"({batch_start + 1}-{min(batch_start + _BATCH_SIZE, total)}/{total})"
            ),
        )

        # Cap workers to DB QueuePool size (3) to avoid pool_timeout contention;
        # writes are coalesced via write_queue, so thread count only gates NSE HTTP.
        _workers = min(_BATCH_SIZE, 3)
        with ThreadPoolExecutor(max_workers=_workers) as pool:
            future_to_symbol = {
                pool.submit(
                    ticker_warehouse.backfill_symbol,
                    sym,
                    deep_repair=deep_by_symbol.get(sym, False),
                ): sym
                for sym in batch
            }
            for future in as_completed(future_to_symbol):
                sym = future_to_symbol[future]
                try:
                    future.result()
                except Exception as e:
                    logger.warning("ticker_backfill_sync: failed for %s: %s", sym, e)

        processed += len(batch)
        completed += len(batch)
        set_checkpoint(CHECKPOINT_TASK, last_symbol=batch[-1])
        # explicit lock yielding
        time.sleep(0.05)
        time.sleep(ticker_warehouse.REQUEST_DELAY_SECONDS)

    if stopped:
        progress = int((completed / total) * 100)
        message = f"Backfill paused at {completed}/{total} symbols"
        update_job_status_sync(JOB_KEY, "paused", progress=progress, message=message)
        logger.info("ticker_backfill_sync: %s", message)
        return

    clear_checkpoint(CHECKPOINT_TASK)
    update_job_status_sync(JOB_KEY, "idle", progress=100, message="Backfill complete")
    logger.info("ticker_backfill_sync: complete")
