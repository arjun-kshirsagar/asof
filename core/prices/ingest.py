"""Fetch daily bars into Postgres.

    python -m core.prices.ingest --file data/seed_tickers.txt --start 2015-01-01 --end 2025-12-31

Idempotent: keyed by (ticker, date, source). A re-fetch overwrites the row, because
vendors revise adjusted closes after each new split or dividend.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
from dataclasses import astuple
from datetime import date
from pathlib import Path

import asyncpg

from core.db import apply_schema, create_pool
from core.prices import Bar, PriceSource, get_source

log = logging.getLogger("asof.prices")
BAR_COLS = ("date", "open", "high", "low", "close", "adj_close", "volume")


async def upsert_bars(conn: asyncpg.Connection, ticker: str, source: str, bars: list[Bar]) -> int:
    if not bars:
        return 0
    async with conn.transaction():
        await conn.execute(
            "CREATE TEMP TABLE _bars_stage ON COMMIT DROP AS "
            f"SELECT ticker, source, {', '.join(BAR_COLS)} FROM prices WITH NO DATA"
        )
        await conn.copy_records_to_table(
            "_bars_stage",
            records=((ticker, source, *astuple(b)) for b in bars),
            columns=("ticker", "source", *BAR_COLS),
        )
        await conn.execute(
            f"""INSERT INTO prices (ticker, source, {', '.join(BAR_COLS)})
                SELECT ticker, source, {', '.join(BAR_COLS)} FROM _bars_stage
                ON CONFLICT (ticker, date, source) DO UPDATE SET
                    open = EXCLUDED.open, high = EXCLUDED.high, low = EXCLUDED.low,
                    close = EXCLUDED.close, adj_close = EXCLUDED.adj_close,
                    volume = EXCLUDED.volume, fetched_at = now()"""
        )
    return len(bars)


async def ingest(
    pool: asyncpg.Pool, source: PriceSource, tickers: list[str], start: date, end: date, concurrency: int = 4
) -> dict[str, int]:
    sem = asyncio.Semaphore(concurrency)

    async def one(t: str) -> tuple[str, int]:
        async with sem:
            bars = await source.get_bars(t, start, end)
        async with pool.acquire() as conn:
            n = await upsert_bars(conn, t, source.name, bars)
        if n == 0:
            log.warning("%-6s no bars from %s", t, source.name)
        else:
            log.info("%-6s %5d bars %s..%s", t, n, bars[0].date, bars[-1].date)
        return t, n

    results = await asyncio.gather(*(one(t) for t in tickers), return_exceptions=True)
    out: dict[str, int] = {}
    for t, r in zip(tickers, results):
        if isinstance(r, BaseException):
            log.error("%-6s failed: %r", t, r)
            out[t] = -1
        else:
            out[t] = r[1]
    return out


async def run(tickers: list[str], start: date, end: date, source_name: str | None) -> None:
    source = get_source(source_name)
    pool = await create_pool()
    try:
        async with pool.acquire() as conn:
            await apply_schema(conn)
        res = await ingest(pool, source, tickers, start, end)
    finally:
        await pool.close()
    empty = [t for t, n in res.items() if n == 0]
    failed = [t for t, n in res.items() if n < 0]
    log.info("done: %d tickers, %d bars, empty: %s, failed: %s",
             len(res), sum(n for n in res.values() if n > 0), empty or "-", failed or "-")


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("tickers", nargs="*")
    p.add_argument("--file", type=Path)
    p.add_argument("--start", type=date.fromisoformat, default=date(2015, 1, 1))
    p.add_argument("--end", type=date.fromisoformat, default=date(2025, 12, 31))
    p.add_argument("--source", help="overrides ASOF_PRICE_SOURCE")
    args = p.parse_args()
    tickers = [t.upper() for t in args.tickers]
    if args.file:
        tickers += [l.split("#", 1)[0].strip().upper() for l in args.file.read_text().splitlines()]
    tickers = list(dict.fromkeys(t for t in tickers if t))
    if not tickers:
        p.error("give tickers or --file")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    asyncio.run(run(tickers, args.start, args.end, args.source))


if __name__ == "__main__":
    main()
