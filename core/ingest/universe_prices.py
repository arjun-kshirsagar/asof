"""Daily prices for every index-membership interval, without trusting a ticker blindly.

    python -m core.ingest.universe_prices

Vendors key history by *today's* symbols. An old ticker can return nothing (delisted),
or another security's prices (FB now belongs to someone else; BBT is no longer BB&T).
So for each interval we pick the symbol from the company's own EDGAR record:

  1. the company still trades as this ticker               -> use it
  2. the company still trades under another ticker         -> use that (FB -> META)
  3. the company is delisted                                -> try the old ticker, but
     reject a series that runs on well past the company's last SEC filing (reused ticker)

Coverage is measured against trading days from a reference series (SPY). Intervals
whose CIK changed (segments) are flagged: the vendor's history for a reverse merger
can belong to the other company (JCI's pre-2016 history on Yahoo is Tyco's).
"""
from __future__ import annotations

import argparse
import asyncio
import bisect
import csv
import logging
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import asyncpg

from core.db import apply_schema, create_pool
from core.prices import Bar, PriceSource, get_source
from core.prices.ingest import upsert_bars

log = logging.getLogger("asof.universe_prices")

ROOT = Path(__file__).resolve().parents[2]
REPORT = ROOT / "data" / "coverage" / "prices.csv"
WINDOW = (date(2015, 1, 1), date(2025, 12, 31))
FETCH = (date(2014, 1, 1), date(2025, 12, 31))  # a year of lookback for trailing metrics
CALENDAR_SYMBOL = "SPY"
OK_COVERAGE = 0.95
REUSE_GRACE = timedelta(days=180)


@dataclass(frozen=True)
class Member:
    ticker: str
    start: date
    end: date | None
    ciks: tuple[int, ...]            # segment CIKs in order
    current_tickers: tuple[str, ...]  # of the last segment's company
    last_filing: date | None          # last periodic filing of the last segment's company


@dataclass
class Choice:
    symbol: str | None
    reason: str


def norm(t: str) -> str:
    return t.replace(".", "-").upper()


def choose_symbol(m: Member) -> Choice:
    cur = [norm(t) for t in m.current_tickers]
    if norm(m.ticker) in cur:
        return Choice(norm(m.ticker), "current_ticker")
    if cur:
        return Choice(cur[0], "company_current_ticker")
    return Choice(norm(m.ticker), "historical_ticker")


def trading_days(calendar: list[date], start: date, end: date | None) -> list[date]:
    lo, hi = max(start, WINDOW[0]), min(end or (WINDOW[1] + timedelta(days=1)), WINDOW[1] + timedelta(days=1))
    return calendar[bisect.bisect_left(calendar, lo): bisect.bisect_left(calendar, hi)]


def assess(m: Member, choice: Choice, bars: list[Bar], calendar: list[date]) -> tuple[str, float | None, str | None]:
    """Returns (status, coverage, review note)."""
    review = "segmented: vendor history may belong to one entity only" if len(set(m.ciks)) > 1 else None
    if not bars:
        return "missing", 0.0, review
    if choice.reason == "historical_ticker" and m.last_filing and bars[-1].date > m.last_filing + REUSE_GRACE:
        return "rejected_reused", None, (
            f"series runs to {bars[-1].date}, company's last periodic filing {m.last_filing}: ticker reused"
        )
    days = trading_days(calendar, m.start, m.end)
    if days and bars[0].date > days[-1]:
        # Starts after the interval ended: another security under the same symbol (DOW is
        # the 2019 Dow Inc, not Dow Chemical; CHK is the post-bankruptcy equity).
        return "rejected_reused", None, f"series starts {bars[0].date}, after the interval ended: a different security"
    if not days:
        return "ok", 1.0, review
    have = {b.date for b in bars}
    cov = sum(d in have for d in days) / len(days)
    return ("ok" if cov >= OK_COVERAGE else "partial"), cov, review


async def load_members(conn: asyncpg.Connection) -> list[Member]:
    rows = await conn.fetch(
        """WITH seg AS (
               SELECT ticker, membership_start,
                      array_agg(cik ORDER BY start_date) AS ciks,
                      (array_agg(cik ORDER BY start_date DESC))[1] AS last_cik
               FROM ticker_cik GROUP BY ticker, membership_start)
           SELECT s.ticker, s.membership_start, m.end_date, s.ciks,
                  coalesce(c.current_tickers, '{}') AS current_tickers,
                  (SELECT max(f.filed) FROM filings f
                   WHERE f.cik = s.last_cik AND f.form IN ('10-K','10-Q','20-F','40-F')) AS last_filing
           FROM seg s
           JOIN index_membership m ON m.index_name = 'sp500' AND m.ticker = s.ticker AND m.start_date = s.membership_start
           LEFT JOIN companies c ON c.cik = s.last_cik
           ORDER BY s.ticker, s.membership_start"""
    )
    return [
        Member(r["ticker"], r["membership_start"], r["end_date"], tuple(c for c in r["ciks"] if c is not None),
               tuple(r["current_tickers"]), r["last_filing"])
        for r in rows
    ]


async def run(source: PriceSource, concurrency: int = 4) -> list[dict]:
    pool = await create_pool(max_size=concurrency + 1)
    try:
        async with pool.acquire() as conn:
            await apply_schema(conn)
            members = await load_members(conn)
        cal_bars = await source.get_bars(CALENDAR_SYMBOL, *FETCH)
        if len(cal_bars) < 2000:
            raise RuntimeError(f"calendar series {CALENDAR_SYMBOL} looks wrong: {len(cal_bars)} bars")
        calendar = [b.date for b in cal_bars]
        async with pool.acquire() as conn:
            await upsert_bars(conn, CALENDAR_SYMBOL, source.name, cal_bars)

        choices = {m: choose_symbol(m) for m in members}
        symbols = sorted({c.symbol for c in choices.values() if c.symbol})
        log.info("%d intervals -> %d distinct symbols to fetch", len(members), len(symbols))
        sem = asyncio.Semaphore(concurrency)
        bars_by_symbol: dict[str, list[Bar]] = {}

        async def fetch(sym: str):
            async with sem:
                bars_by_symbol[sym] = await source.get_bars(sym, *FETCH)

        res = await asyncio.gather(*(fetch(s) for s in symbols), return_exceptions=True)
        for s, r in zip(symbols, res):
            if isinstance(r, BaseException):
                log.error("%s failed: %r", s, r)

        out = []
        async with pool.acquire() as conn:
            stored: set[str] = set()
            for m in members:
                ch = choices[m]
                if ch.symbol not in bars_by_symbol:
                    status, cov, review = "error", None, "fetch failed; re-run"
                    bars: list[Bar] = []
                else:
                    bars = bars_by_symbol[ch.symbol]
                    status, cov, review = assess(m, ch, bars, calendar)
                if status in ("ok", "partial") and ch.symbol not in stored:
                    await upsert_bars(conn, ch.symbol, source.name, bars)
                    stored.add(ch.symbol)
                rec = {
                    "ticker": m.ticker, "membership_start": m.start, "membership_end": m.end,
                    "symbol": ch.symbol if status in ("ok", "partial") else None, "source": source.name,
                    "reason": ch.reason, "status": status, "coverage": cov,
                    "first_date": bars[0].date if bars and status in ("ok", "partial") else None,
                    "last_date": bars[-1].date if bars and status in ("ok", "partial") else None,
                    "review": review,
                }
                out.append(rec)
            await conn.execute("DELETE FROM price_series WHERE source = $1", source.name)
            await conn.executemany(
                """INSERT INTO price_series (ticker, membership_start, membership_end, symbol, source, reason,
                                             status, coverage, first_date, last_date, review)
                   VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)""",
                [tuple(r.values()) for r in out],
            )
    finally:
        await pool.close()
    return out


def write_report(rows: list[dict]) -> None:
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    with REPORT.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        for r in rows:
            w.writerow({k: ("" if v is None else round(v, 3) if isinstance(v, float) else v) for k, v in r.items()})


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--source", help="overrides ASOF_PRICE_SOURCE")
    args = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    rows = asyncio.run(run(get_source(args.source)))
    write_report(rows)
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    log.info("price coverage by interval: %s -> %s", counts, REPORT.relative_to(ROOT))


if __name__ == "__main__":
    main()
