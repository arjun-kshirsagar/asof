"""Async, rate-limited, idempotent ingestion of SEC EDGAR companyfacts into Postgres.

    python -m core.ingest.edgar --file data/seed_tickers.txt
    python -m core.ingest.edgar AAPL MSFT GOOGL

SEC fair-access rules: at most 10 requests/s and a User-Agent naming you
("Name email@example.com"). We default to 8 req/s. Re-running is safe: every row is
keyed by (cik, concept, unit, period, accession) and duplicates are ignored.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import random
import sys
import time
from dataclasses import astuple, dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterable

import asyncpg
import httpx

from core.db import apply_schema, create_pool

log = logging.getLogger("asof.edgar")

TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"
TAXONOMIES = ("us-gaap", "dei")
RETRY_STATUS = {429, 500, 502, 503, 504}


@dataclass(frozen=True, slots=True)
class FactRow:
    cik: int
    taxonomy: str
    concept: str
    unit: str
    period_start: date | None
    period_end: date
    value: Decimal
    accn: str
    form: str
    fy: int | None
    fp: str | None
    filed: date
    frame: str | None


COLUMNS = tuple(FactRow.__dataclass_fields__)


class RateLimiter:
    """Spaces calls at least 1/rate seconds apart, across all tasks."""

    def __init__(self, rate: float):
        self._interval = 1.0 / rate
        self._next = 0.0
        self._lock = asyncio.Lock()

    async def wait(self) -> None:
        async with self._lock:
            now = time.monotonic()
            if self._next > now:
                await asyncio.sleep(self._next - now)
            self._next = max(now, self._next) + self._interval


class EdgarClient:
    def __init__(self, user_agent: str, *, rate: float = 8.0, max_retries: int = 5):
        if not user_agent or "@" not in user_agent:
            raise ValueError('SEC_USER_AGENT must look like "Your Name you@example.com"')
        self._http = httpx.AsyncClient(
            headers={"User-Agent": user_agent, "Accept-Encoding": "gzip, deflate"},
            timeout=httpx.Timeout(30.0),
            follow_redirects=True,
        )
        self._limiter = RateLimiter(rate)
        self._max_retries = max_retries

    async def __aenter__(self) -> "EdgarClient":
        return self

    async def __aexit__(self, *exc) -> None:
        await self._http.aclose()

    async def get_json(self, url: str) -> Any | None:
        """GET with rate limiting and exponential backoff. Returns None on 404."""
        for attempt in range(self._max_retries):
            await self._limiter.wait()
            try:
                r = await self._http.get(url)
            except httpx.TransportError as e:
                log.warning("transport error on %s: %s", url, e)
            else:
                if r.status_code == 404:
                    return None
                if r.status_code not in RETRY_STATUS:
                    r.raise_for_status()
                    return r.json()
                log.warning("HTTP %s on %s", r.status_code, url)
            await asyncio.sleep(2**attempt + random.random())
        raise RuntimeError(f"gave up on {url} after {self._max_retries} attempts")

    async def ticker_map(self) -> dict[str, tuple[int, str]]:
        """TICKER -> (cik, company name)."""
        data = await self.get_json(TICKERS_URL)
        return {v["ticker"].upper(): (int(v["cik_str"]), v["title"]) for v in data.values()}

    async def company_facts(self, cik: int) -> dict | None:
        return await self.get_json(FACTS_URL.format(cik=cik))


def parse_companyfacts(payload: dict, taxonomies: Iterable[str] = TAXONOMIES) -> list[FactRow]:
    cik = int(payload["cik"])
    rows: list[FactRow] = []
    for taxonomy in taxonomies:
        for concept, body in payload.get("facts", {}).get(taxonomy, {}).items():
            for unit, entries in body.get("units", {}).items():
                for e in entries:
                    if "filed" not in e or "end" not in e or e.get("val") is None:
                        continue
                    rows.append(
                        FactRow(
                            cik=cik,
                            taxonomy=taxonomy,
                            concept=concept,
                            unit=unit,
                            period_start=date.fromisoformat(e["start"]) if e.get("start") else None,
                            period_end=date.fromisoformat(e["end"]),
                            value=Decimal(str(e["val"])),
                            accn=e["accn"],
                            form=e.get("form") or "",
                            fy=e.get("fy"),
                            fp=e.get("fp"),
                            filed=date.fromisoformat(e["filed"]),
                            frame=e.get("frame"),
                        )
                    )
    return rows


async def upsert_company(conn: asyncpg.Connection, cik: int, ticker: str, name: str | None) -> None:
    await conn.execute(
        """INSERT INTO companies (cik, ticker, name) VALUES ($1, $2, $3)
           ON CONFLICT (cik) DO UPDATE SET ticker = EXCLUDED.ticker, name = EXCLUDED.name""",
        cik, ticker, name,
    )


async def upsert_facts(conn: asyncpg.Connection, rows: list[FactRow]) -> int:
    """Bulk-load via COPY into a staging table, then insert new rows only. Returns # new rows."""
    if not rows:
        return 0
    cols = ", ".join(COLUMNS)
    async with conn.transaction():
        await conn.execute(
            f"CREATE TEMP TABLE _facts_stage ON COMMIT DROP AS SELECT {cols} FROM facts WITH NO DATA"
        )
        await conn.copy_records_to_table("_facts_stage", records=map(astuple, rows), columns=COLUMNS)
        status = await conn.execute(
            f"""INSERT INTO facts ({cols})
                SELECT DISTINCT ON (cik, taxonomy, concept, unit, period_start, period_end, accn) {cols}
                FROM _facts_stage
                ON CONFLICT ON CONSTRAINT facts_natural_key DO NOTHING"""
        )
    return int(status.rsplit(" ", 1)[1])


async def ingest_ticker(
    client: EdgarClient, pool: asyncpg.Pool, ticker: str, cik: int, name: str | None
) -> tuple[int, int]:
    payload = await client.company_facts(cik)
    if payload is None:
        log.warning("%s (CIK %s): no companyfacts", ticker, cik)
        return 0, 0
    rows = parse_companyfacts(payload)
    async with pool.acquire() as conn:
        await upsert_company(conn, cik, ticker, name or payload.get("entityName"))
        n_new = await upsert_facts(conn, rows)
        await conn.execute(
            "INSERT INTO ingest_log (cik, source, n_rows, n_new) VALUES ($1, 'companyfacts', $2, $3)",
            cik, len(rows), n_new,
        )
    log.info("%-6s CIK %-8s %7d rows, %7d new", ticker, cik, len(rows), n_new)
    return len(rows), n_new


async def run(tickers: list[str], *, user_agent: str, concurrency: int = 8) -> None:
    pool = await create_pool(max_size=concurrency)
    try:
        async with pool.acquire() as conn:
            await apply_schema(conn)
        async with EdgarClient(user_agent) as client:
            tmap = await client.ticker_map()
            missing = [t for t in tickers if t not in tmap]
            if missing:
                log.warning("not in SEC ticker map (delisted/renamed?): %s", ", ".join(missing))
            sem = asyncio.Semaphore(concurrency)

            async def one(t: str):
                async with sem:
                    cik, name = tmap[t]
                    return await ingest_ticker(client, pool, t, cik, name)

            results = await asyncio.gather(
                *(one(t) for t in tickers if t in tmap), return_exceptions=True
            )
        failed = [r for r in results if isinstance(r, BaseException)]
        for err in failed:
            log.error("failed: %r", err)
        ok = [r for r in results if not isinstance(r, BaseException)]
        log.info(
            "done: %d tickers, %d rows seen, %d new, %d failed",
            len(ok), sum(r[0] for r in ok), sum(r[1] for r in ok), len(failed),
        )
    finally:
        await pool.close()


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("tickers", nargs="*")
    p.add_argument("--file", type=Path, help="one ticker per line; # comments allowed")
    p.add_argument("--concurrency", type=int, default=8)
    args = p.parse_args()

    tickers = [t.upper() for t in args.tickers]
    if args.file:
        for line in args.file.read_text().splitlines():
            line = line.split("#", 1)[0].strip()
            if line:
                tickers.append(line.upper())
    if not tickers:
        p.error("give tickers or --file")
    ua = os.environ.get("SEC_USER_AGENT", "")
    if not ua:
        sys.exit('set SEC_USER_AGENT="Your Name you@example.com" (SEC requires it)')

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    asyncio.run(run(list(dict.fromkeys(tickers)), user_agent=ua, concurrency=args.concurrency))


if __name__ == "__main__":
    main()
