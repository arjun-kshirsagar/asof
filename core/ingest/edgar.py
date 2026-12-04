"""Async, rate-limited, idempotent ingestion of SEC EDGAR companyfacts into Postgres.

    python -m core.ingest.edgar --file data/seed_tickers.txt
    python -m core.ingest.edgar AAPL MSFT GOOGL
    python -m core.ingest.edgar --universe            # every CIK in ticker_cik

SEC fair-access rules: at most 10 requests/s and a User-Agent naming you
("Name email@example.com"). We default to 8 req/s. Re-running is safe: every row is
keyed by (cik, concept, unit, period, accession) and duplicates are ignored.
"""
from __future__ import annotations

import argparse
import hashlib
import json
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
    """Rate-limited SEC client. With `cache_dir`, responses for calls made with
    cache=True are kept on disk, so re-runs don't refetch (pass refresh=True to bypass)."""

    def __init__(
        self,
        user_agent: str,
        *,
        rate: float = 8.0,
        max_retries: int = 5,
        cache_dir: Path | None = None,
        refresh: bool = False,
    ):
        if not user_agent or "@" not in user_agent:
            raise ValueError('SEC_USER_AGENT must look like "Your Name you@example.com"')
        self._http = httpx.AsyncClient(
            headers={"User-Agent": user_agent, "Accept-Encoding": "gzip, deflate"},
            timeout=httpx.Timeout(30.0),
            follow_redirects=True,
        )
        self._limiter = RateLimiter(rate)
        self._max_retries = max_retries
        self._cache_dir = cache_dir
        self._refresh = refresh
        if cache_dir:
            cache_dir.mkdir(parents=True, exist_ok=True)

    async def __aenter__(self) -> "EdgarClient":
        return self

    async def __aexit__(self, *exc) -> None:
        await self._http.aclose()

    def _cache_path(self, url: str, params: dict | None) -> Path | None:
        if not self._cache_dir:
            return None
        key = url + "?" + "&".join(f"{k}={v}" for k, v in sorted((params or {}).items()))
        return self._cache_dir / hashlib.sha256(key.encode()).hexdigest()

    async def get_text(self, url: str, params: dict | None = None, *, cache: bool = False) -> str | None:
        """GET with rate limiting and exponential backoff. Returns None on 404."""
        path = self._cache_path(url, params) if cache else None
        if path and path.exists() and not self._refresh:
            text = path.read_text()
            return None if text == "\0404" else text
        for attempt in range(self._max_retries):
            await self._limiter.wait()
            try:
                r = await self._http.get(url, params=params)
            except httpx.TransportError as e:
                log.warning("transport error on %s: %s", url, e)
            else:
                if r.status_code == 404:
                    if path:
                        path.write_text("\0404")
                    return None
                if r.status_code not in RETRY_STATUS:
                    r.raise_for_status()
                    if path:
                        path.write_text(r.text)
                    return r.text
                log.warning("HTTP %s on %s", r.status_code, url)
            await asyncio.sleep(2**attempt + random.random())
        raise RuntimeError(f"gave up on {url} after {self._max_retries} attempts")

    async def get_json(self, url: str, params: dict | None = None, *, cache: bool = False) -> Any | None:
        text = await self.get_text(url, params, cache=cache)
        return None if text is None else json.loads(text)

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


async def ingest_cik(client: EdgarClient, pool: asyncpg.Pool, cik: int, since: date | None) -> tuple[int, int]:
    """Companyfacts for one CIK whose `companies` row already exists (from core.tickers).
    Facts filed before `since` are dropped to keep the table lean."""
    payload = await client.company_facts(cik)
    if payload is None:
        log.warning("CIK %s: no companyfacts", cik)
        n_rows = n_new = 0
    else:
        rows = [r for r in parse_companyfacts(payload) if since is None or r.filed >= since]
        async with pool.acquire() as conn:
            n_new = await upsert_facts(conn, rows)
        n_rows = len(rows)
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO ingest_log (cik, source, n_rows, n_new) VALUES ($1, 'companyfacts', $2, $3)",
            cik, n_rows, n_new,
        )
    log.info("CIK %-8s %7d rows, %7d new", cik, n_rows, n_new)
    return n_rows, n_new


async def run_universe(*, user_agent: str, since: date, refresh: bool, concurrency: int = 6) -> None:
    """Every CIK in ticker_cik (all S&P 500 members 2015-2025, every entity segment)."""
    pool = await create_pool(max_size=concurrency + 1)
    try:
        async with pool.acquire() as conn:
            await apply_schema(conn)
            ciks = [r["cik"] for r in await conn.fetch(
                """SELECT DISTINCT cik FROM ticker_cik WHERE cik IS NOT NULL
                   AND ($1 OR cik NOT IN (SELECT cik FROM ingest_log WHERE source = 'companyfacts'))
                   ORDER BY cik""", refresh)]
        log.info("%d CIKs to ingest", len(ciks))
        sem = asyncio.Semaphore(concurrency)
        async with EdgarClient(user_agent) as client:
            async def one(cik: int):
                async with sem:
                    return await ingest_cik(client, pool, cik, since)

            results = await asyncio.gather(*(one(c) for c in ciks), return_exceptions=True)
        failed = [(c, r) for c, r in zip(ciks, results) if isinstance(r, BaseException)]
        for c, err in failed:
            log.error("CIK %s failed: %r", c, err)
        ok = [r for r in results if not isinstance(r, BaseException)]
        log.info("done: %d CIKs, %d rows, %d new, %d failed (re-run to retry failures)",
                 len(ok), sum(r[0] for r in ok), sum(r[1] for r in ok), len(failed))
    finally:
        await pool.close()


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
    p.add_argument("--universe", action="store_true", help="every CIK in ticker_cik (run core.tickers first)")
    p.add_argument("--since", type=date.fromisoformat, default=date(2012, 1, 1), help="with --universe: drop facts filed earlier")
    p.add_argument("--refresh", action="store_true", help="with --universe: re-fetch CIKs already ingested")
    args = p.parse_args()
    from core.config import sec_user_agent

    if args.universe:
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
        logging.getLogger("httpx").setLevel(logging.WARNING)
        asyncio.run(run_universe(user_agent=sec_user_agent(), since=args.since, refresh=args.refresh,
                                 concurrency=min(args.concurrency, 6)))
        return

    tickers = [t.upper() for t in args.tickers]
    if args.file:
        for line in args.file.read_text().splitlines():
            line = line.split("#", 1)[0].strip()
            if line:
                tickers.append(line.upper())
    if not tickers:
        p.error("give tickers, --file or --universe")
    ua = sec_user_agent()  # reads .env; exits with a message if missing

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    asyncio.run(run(list(dict.fromkeys(tickers)), user_agent=ua, concurrency=args.concurrency))


if __name__ == "__main__":
    main()
