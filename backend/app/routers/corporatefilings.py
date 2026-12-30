"""Router for corporate filings endpoints.

GET /corporatefilings/{symbol}
  - Returns cached CSV if it exists and is < 30 days old.
  - Otherwise fetches fresh data from NSE, stores it in the DB, and returns
    the new CSV.
"""

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models.corporatefilings import CorporateFiling
from app.services.nse_client import nse_client

logger = logging.getLogger(__name__)

router = APIRouter()

_STALE_AFTER = timedelta(days=7)
_MONTH_ORDER = {
    "Jan": 1, "Feb": 2, "Mar": 3, "Apr": 4, "May": 5, "Jun": 6,
    "Jul": 7, "Aug": 8, "Sep": 9, "Oct": 10, "Nov": 11, "Dec": 12,
}


def _quarters_to_csv(quarterly_results: dict) -> str:
    """Flatten Screener's year -> month -> metrics map into pipe CSV."""
    # Each item: (year number, month number, period label, metrics dict)
    periods: list[tuple[int, int, str, dict]] = []
    for year, months in (quarterly_results or {}).items():
        for month_label, metrics in (months or {}).items():
            parts = month_label.split()
            month_num = _MONTH_ORDER.get(parts[0] if parts else "", 99)
            label = f"{month_label} {year}"
            periods.append((int(year) if str(year).isdigit() else 0, month_num, label, metrics))
    periods.sort(key=lambda item: (item[0], item[1], item[2]))
    labels = [item[2] for item in periods]
    metric_names: list[str] = []
    for _year, _month, _label, metrics in periods:
        for name in (metrics or {}):
            if name not in metric_names:
                metric_names.append(name)

    import csv
    import io

    buf = io.StringIO()
    writer = csv.writer(buf, delimiter="|", lineterminator="\n")
    writer.writerow(["Metric", *labels])
    for name in metric_names:
        writer.writerow([
            name,
            *[(metrics or {}).get(name, "") or "" for _y, _m, _label, metrics in periods],
        ])
    return buf.getvalue()


async def _fetch_and_upsert(symbol: str, db: AsyncSession) -> str:
    """Fetch fresh quarterly results from Screener and persist them as CSV.

    The legacy NSE path used ``nsepython.nse_past_results``, which returned
    stale 2023-2024 columns. Screener's quarterly table is the live source.
    """
    from bs4 import BeautifulSoup
    from app.services.screener_client import _parse_all_quarters, screener_client

    try:
        html = await screener_client.get_company_html(symbol, consolidated=True)
        quarterly = _parse_all_quarters(BeautifulSoup(html, "lxml"))
        if not quarterly:
            raise ValueError("Screener returned no quarterly results")
        csv_text = _quarters_to_csv(quarterly)
    except Exception as exc:
        logger.exception("Corporate filings fetch failed for %s", symbol)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to fetch corporate filings for {symbol}: {exc}",
        ) from exc

    now = datetime.now(tz=timezone.utc).replace(tzinfo=None)

    record = await db.get(CorporateFiling, symbol)
    if record is None:
        record = CorporateFiling(
            symbol=symbol,
            csv_data=csv_text,
            last_fetched_at=now,
        )
        db.add(record)
    else:
        record.csv_data = csv_text
        record.last_fetched_at = now

    await db.commit()
    logger.info("Corporate filings refreshed for %s", symbol)
    return csv_text


@router.get(
    "/corporatefilings/{symbol}",
    tags=["corporatefilings"],
    response_class=Response,
    responses={
        200: {"content": {"text/csv": {}}, "description": "Pipe-delimited CSV of quarterly results"},
        404: {"description": "Symbol not found"},
        502: {"description": "NSE upstream error"},
    },
)
async def get_corporate_filings(
    symbol: str,
    db: AsyncSession = Depends(get_db),
) -> Response:
    """Return quarterly financial results for *symbol* as a pipe-delimited CSV.

    The response is served from the local cache when the data is less than
    30 days old.  A stale or missing record triggers a live fetch from NSE,
    which updates the cache before responding.
    """
    symbol = symbol.upper().strip()

    record = await db.get(CorporateFiling, symbol)

    now = datetime.now(tz=timezone.utc).replace(tzinfo=None)
    current_year = str(datetime.now(tz=timezone.utc).year)
    needs_refresh = (
        record is None
        or (now - record.last_fetched_at) > _STALE_AFTER
        or current_year not in (record.csv_data or "")
    )

    if needs_refresh:
        csv_text = await _fetch_and_upsert(symbol, db)
    else:
        csv_text = record.csv_data  # type: ignore[union-attr]

    return Response(
        content=csv_text,
        media_type="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="{symbol}_filings.csv"',
        },
    )
