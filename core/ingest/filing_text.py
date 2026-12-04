"""Fetch the text of 8-K filings: the 8-K body and EX-99 exhibits (press releases).

    python -m core.ingest.filing_text --items 2.02 --since 2015-01-01 --until 2025-12-31 --limit 300
    python -m core.ingest.filing_text --accn 0000320193-24-000005

Uses EDGAR's full submission file (<accn>.txt), one request per filing, which carries
every document with its <TYPE>. Already-fetched filings are skipped. Text is stored in
Postgres (filing_docs), never in git.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import re
from dataclasses import dataclass
from datetime import date
from html.parser import HTMLParser

import asyncpg

from core.db import apply_schema, create_pool
from core.ingest.edgar import EdgarClient

log = logging.getLogger("asof.filing_text")

FULL_TXT = "https://www.sec.gov/Archives/edgar/data/{cik}/{nodash}/{accn}.txt"
KEEP = re.compile(r"^(8-K(/A)?|EX-99(\.\d+)?)$", re.I)
_DOC = re.compile(r"<DOCUMENT>(.*?)</DOCUMENT>", re.S | re.I)
_TAG = lambda name: re.compile(rf"<{name}>([^\n<]*)", re.I)  # noqa: E731
_TEXT = re.compile(r"<TEXT>(.*?)</TEXT>", re.S | re.I)


class _Text(HTMLParser):
    BLOCK = {"p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6", "table", "section"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "head"):
            self._skip += 1
        elif tag in self.BLOCK:
            self.parts.append("\n")
        elif tag in ("td", "th"):
            self.parts.append(" | ")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "head"):
            self._skip = max(0, self._skip - 1)
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def html_to_text(html: str) -> str:
    if "<" not in html:
        return _tidy(html)
    p = _Text()
    p.feed(html)
    return _tidy("".join(p.parts))


def _tidy(s: str) -> str:
    s = s.replace("\xa0", " ")
    lines = [" ".join(l.split()) for l in s.splitlines()]
    out, blank = [], False
    for l in lines:
        if not l.replace("|", "").strip():  # blank, or an empty table row
            if not blank and out:
                out.append("")
            blank = True
        else:
            out.append(l)
            blank = False
    return "\n".join(out).strip()


@dataclass(frozen=True)
class Doc:
    seq: int
    doc_type: str
    filename: str | None
    text: str


def parse_full_submission(raw: str) -> list[Doc]:
    """Split an EDGAR full submission into the documents we keep (8-K body, EX-99.x)."""
    docs = []
    for i, block in enumerate(_DOC.findall(raw)):
        t = _TAG("TYPE").search(block)
        dtype = t.group(1).strip() if t else ""
        if not KEEP.match(dtype):
            continue
        fn = _TAG("FILENAME").search(block)
        body = _TEXT.search(block)
        text = html_to_text(body.group(1) if body else "")
        if text:
            docs.append(Doc(i, dtype.upper(), fn.group(1).strip() if fn else None, text))
    return docs


async def fetch_filing(client: EdgarClient, conn: asyncpg.Connection, cik: int, accn: str) -> int:
    """Fetch and store one filing's documents. Returns the number of docs stored (0 if cached)."""
    if await conn.fetchval("SELECT 1 FROM filing_docs WHERE cik = $1 AND accn = $2 LIMIT 1", cik, accn):
        return 0
    raw = await client.get_text(FULL_TXT.format(cik=cik, nodash=accn.replace("-", ""), accn=accn))
    docs = parse_full_submission(raw or "")
    if not docs:  # record that we looked, so we don't refetch
        docs = [Doc(-1, "NONE", None, "")]
    await conn.executemany(
        """INSERT INTO filing_docs (cik, accn, seq, doc_type, filename, text) VALUES ($1,$2,$3,$4,$5,$6)
           ON CONFLICT DO NOTHING""",
        [(cik, accn, d.seq, d.doc_type, d.filename, d.text) for d in docs],
    )
    return len(docs)


async def get_text(conn: asyncpg.Connection, cik: int, accn: str) -> dict[str, str]:
    """Stored text by document type ({'8-K': ..., 'EX-99.1': ...}); empty if not fetched."""
    rows = await conn.fetch(
        "SELECT doc_type, text FROM filing_docs WHERE cik = $1 AND accn = $2 AND seq >= 0 ORDER BY seq", cik, accn)
    return {r["doc_type"]: r["text"] for r in rows}


async def run(args) -> None:
    from core.config import sec_user_agent

    pool = await create_pool(max_size=6)
    try:
        async with pool.acquire() as conn:
            await apply_schema(conn)
            if args.accn:
                targets = await conn.fetch("SELECT DISTINCT cik, accn FROM filings WHERE accn = ANY($1)", args.accn)
            else:
                targets = await conn.fetch(
                    """SELECT DISTINCT cik, accn, filed FROM member_8k
                       WHERE filed BETWEEN $1 AND $2
                         AND ($3::text[] IS NULL OR string_to_array(coalesce(items, ''), ',') && $3)
                         AND NOT EXISTS (SELECT 1 FROM filing_docs d WHERE d.cik = member_8k.cik AND d.accn = member_8k.accn)
                       ORDER BY filed LIMIT $4""",
                    args.since, args.until, args.items, args.limit,
                )
        log.info("%d filings to fetch", len(targets))
        sem = asyncio.Semaphore(6)
        async with EdgarClient(sec_user_agent()) as client:
            async def one(r):
                async with sem, pool.acquire() as conn:
                    return await fetch_filing(client, conn, r["cik"], r["accn"])

            res = await asyncio.gather(*(one(r) for r in targets), return_exceptions=True)
        errs = [r for r in res if isinstance(r, BaseException)]
        for e in errs[:5]:
            log.error("failed: %r", e)
        log.info("done: %d fetched, %d failed", len(res) - len(errs), len(errs))
    finally:
        await pool.close()


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--accn", nargs="*")
    p.add_argument("--items", nargs="*", help="8-K item codes, e.g. 2.02 5.02")
    p.add_argument("--since", type=date.fromisoformat, default=date(2015, 1, 1))
    p.add_argument("--until", type=date.fromisoformat, default=date(2025, 12, 31))
    p.add_argument("--limit", type=int, default=100)
    args = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
