"""8-K events with point-in-time visibility.

EDGAR's acceptanceDateTime is real UTC (checked against the filing headers, which are in
Eastern time). Earnings 8-Ks usually land just after the 16:00 close, so date-level
visibility leaks a full session: an 8-K accepted at 16:30 must not inform that day's trades.

Rule: an event is visible for decisions in session D only if it was accepted before
D's 09:30 ET open. Filings without an acceptance time fall back to their filing date,
visible from the next session.
"""
from __future__ import annotations

import bisect
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import asyncpg

ET = ZoneInfo("America/New_York")
OPEN = time(9, 30)


def session_open(d: date) -> datetime:
    return datetime.combine(d, OPEN, tzinfo=ET)


def visible_session(accepted_at: datetime | None, filed: date, calendar: list[date]) -> date | None:
    """First trading session whose open is after the event became public. `calendar` is a
    sorted list of trading days (e.g. SPY's bars). None if it falls after the calendar."""
    if accepted_at is None:
        i = bisect.bisect_right(calendar, filed)  # next session after the filing date
    else:
        local = accepted_at.astimezone(ET)
        i = bisect.bisect_left(calendar, local.date())
        if i < len(calendar) and calendar[i] == local.date() and local.time() >= OPEN:
            i += 1
    return calendar[i] if i < len(calendar) else None


@dataclass(frozen=True)
class Event:
    ticker: str
    cik: int
    accn: str
    form: str
    filed: date
    accepted_at: datetime | None
    items: tuple[str, ...]


async def events_as_of(
    conn: asyncpg.Connection,
    session: date,
    *,
    tickers: list[str] | None = None,
    items: list[str] | None = None,
    lookback_days: int = 30,
) -> list[Event]:
    """8-Ks of index members visible at the open of `session`, filed in the last `lookback_days`."""
    cutoff = session_open(session)
    rows = await conn.fetch(
        """SELECT ticker, cik, accn, form, filed, accepted_at, items FROM member_8k
           WHERE filed >= $2 AND filed <= $3
             AND (CASE WHEN accepted_at IS NOT NULL THEN accepted_at < $1 ELSE filed < $3 END)
             AND ($4::text[] IS NULL OR ticker = ANY($4))
             AND ($5::text[] IS NULL OR string_to_array(coalesce(items, ''), ',') && $5)
           ORDER BY coalesce(accepted_at, filed::timestamptz), accn""",
        cutoff, session - timedelta(days=lookback_days), session, tickers, items,
    )
    return [
        Event(r["ticker"], r["cik"], r["accn"], r["form"], r["filed"], r["accepted_at"],
              tuple(i for i in (r["items"] or "").split(",") if i))
        for r in rows
    ]
