"""Historical index membership: who was in the index on a given date.

Using today's members for a 2015 backtest is survivorship bias. Every universe
lookup goes through universe_as_of().
"""
from __future__ import annotations

import csv
import io
from dataclasses import dataclass
from datetime import date

import asyncpg


@dataclass(frozen=True, slots=True)
class Interval:
    ticker: str
    start: date
    end: date | None  # exclusive; None = still a member as of the last snapshot


def parse_snapshots(text: str) -> list[tuple[date, frozenset[str]]]:
    """Parse a `date,tickers` CSV of full-membership snapshots. Returns them sorted by date."""
    snaps = [
        (date.fromisoformat(r["date"]), frozenset(t.strip() for t in r["tickers"].split(",") if t.strip()))
        for r in csv.DictReader(io.StringIO(text))
    ]
    snaps.sort(key=lambda s: s[0])
    return snaps


def snapshots_to_intervals(snaps: list[tuple[date, frozenset[str]]]) -> list[Interval]:
    """A ticker is a member from the first snapshot it appears in until the first one it's absent
    from. A ticker that leaves and re-joins gets two intervals."""
    open_: dict[str, date] = {}
    out: list[Interval] = []
    for d, members in snaps:
        for t in members - open_.keys():
            open_[t] = d
        for t in [t for t in open_ if t not in members]:
            out.append(Interval(t, open_.pop(t), d))
    out.extend(Interval(t, s, None) for t, s in open_.items())
    return sorted(out, key=lambda i: (i.ticker, i.start))


async def replace_membership(
    conn: asyncpg.Connection, index_name: str, intervals: list[Interval], source: str
) -> int:
    """Replace all rows for one index in a single transaction (idempotent full refresh)."""
    async with conn.transaction():
        await conn.execute("DELETE FROM index_membership WHERE index_name = $1", index_name)
        await conn.copy_records_to_table(
            "index_membership",
            records=[(index_name, i.ticker, i.start, i.end, source) for i in intervals],
            columns=("index_name", "ticker", "start_date", "end_date", "source"),
        )
    return len(intervals)


async def universe_as_of(conn: asyncpg.Connection, d: date, index_name: str = "sp500") -> list[str]:
    """Tickers in the index on date `d` (membership changes take effect on their start date)."""
    rows = await conn.fetch(
        """SELECT ticker FROM index_membership
           WHERE index_name = $1 AND start_date <= $2 AND (end_date IS NULL OR end_date > $2)
           ORDER BY ticker""",
        index_name, d,
    )
    return [r["ticker"] for r in rows]
