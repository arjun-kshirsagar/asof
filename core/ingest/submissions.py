"""EDGAR submissions API: company metadata and the full filing index.

https://data.sec.gov/submissions/CIK##########.json holds the most recent ~1000
filings in `filings.recent`, and older ones in separate pages listed in
`filings.files`. We fetch the older pages that reach back to `since`.
"""
from __future__ import annotations

import logging
from dataclasses import astuple, dataclass, field
from datetime import date, datetime

import asyncpg

from core.ingest.edgar import EdgarClient

log = logging.getLogger("asof.submissions")

SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik:010d}.json"
PAGE_URL = "https://data.sec.gov/submissions/{name}"
PERIODIC_FORMS = frozenset({"10-K", "10-Q", "10-K405", "10-KT", "20-F", "40-F", "10-K/A", "10-Q/A"})


@dataclass(frozen=True, slots=True)
class Filing:
    cik: int
    accn: str
    form: str
    filed: date
    accepted_at: datetime | None
    report_date: date | None
    items: str | None
    primary_doc: str | None


@dataclass
class Company:
    cik: int
    name: str
    sic: str | None
    tickers: list[str]
    former_names: list[dict] = field(default_factory=list)  # {name, from, to}
    filings: list[Filing] = field(default_factory=list)


def _d(s: str | None) -> date | None:
    return date.fromisoformat(s[:10]) if s else None


def _dt(s: str | None) -> datetime | None:
    return datetime.fromisoformat(s.replace("Z", "+00:00")) if s else None


def parse_filings_block(cik: int, block: dict) -> list[Filing]:
    """Parse the column-oriented arrays used both in `filings.recent` and in older pages."""
    n = len(block.get("accessionNumber", []))
    col = lambda k: block.get(k) or [None] * n  # noqa: E731
    return [
        Filing(
            cik=cik,
            accn=a,
            form=f,
            filed=date.fromisoformat(fd),
            accepted_at=_dt(acc),
            report_date=_d(rd),
            items=it or None,
            primary_doc=pd or None,
        )
        for a, f, fd, acc, rd, it, pd in zip(
            col("accessionNumber"), col("form"), col("filingDate"), col("acceptanceDateTime"),
            col("reportDate"), col("items"), col("primaryDocument"),
        )
        if a and f and fd
    ]


def parse_submissions(payload: dict) -> tuple[Company, list[str]]:
    """Returns the company (with recent filings) and the names of older pages, newest first."""
    cik = int(payload["cik"])
    c = Company(
        cik=cik,
        name=payload.get("name") or "",
        sic=payload.get("sic") or None,
        tickers=[t for t in payload.get("tickers") or [] if t],
        former_names=[
            {"name": f.get("name"), "from": (f.get("from") or "")[:10] or None, "to": (f.get("to") or "")[:10] or None}
            for f in payload.get("formerNames") or []
        ],
        filings=parse_filings_block(cik, payload.get("filings", {}).get("recent", {})),
    )
    return c, payload.get("filings", {}).get("files", [])


async def fetch_company(client: EdgarClient, cik: int, since: date) -> Company | None:
    payload = await client.get_json(SUBMISSIONS_URL.format(cik=cik), cache=True)
    if payload is None:
        return None
    company, pages = parse_submissions(payload)
    for p in pages:
        if p.get("filingTo") and date.fromisoformat(p["filingTo"]) < since:
            continue
        page = await client.get_json(PAGE_URL.format(name=p["name"]), cache=True)
        if page:
            company.filings.extend(parse_filings_block(cik, page))
    company.filings = [f for f in company.filings if f.filed >= since]
    return company


async def upsert_company_meta(conn: asyncpg.Connection, c: Company, fallback_ticker: str) -> None:
    import json

    await conn.execute(
        """INSERT INTO companies (cik, ticker, name, sic, current_tickers, former_names, submissions_fetched_at)
           VALUES ($1, $2, $3, $4, $5, $6::jsonb, now())
           ON CONFLICT (cik) DO UPDATE SET name = EXCLUDED.name, sic = EXCLUDED.sic,
               current_tickers = EXCLUDED.current_tickers, former_names = EXCLUDED.former_names,
               submissions_fetched_at = now(),
               ticker = COALESCE(EXCLUDED.current_tickers[1], companies.ticker)""",
        c.cik, (c.tickers or [fallback_ticker])[0], c.name, c.sic, c.tickers, json.dumps(c.former_names),
    )


async def upsert_filings(conn: asyncpg.Connection, filings: list[Filing]) -> int:
    if not filings:
        return 0
    cols = Filing.__dataclass_fields__
    async with conn.transaction():
        await conn.execute(f"CREATE TEMP TABLE _filings_stage ON COMMIT DROP AS SELECT {', '.join(cols)} FROM filings WITH NO DATA")
        await conn.copy_records_to_table("_filings_stage", records=map(astuple, filings), columns=tuple(cols))
        status = await conn.execute(
            f"""INSERT INTO filings ({', '.join(cols)})
                SELECT DISTINCT ON (cik, accn) {', '.join(cols)} FROM _filings_stage
                ON CONFLICT (cik, accn) DO NOTHING"""
        )
    return int(status.rsplit(" ", 1)[1])
