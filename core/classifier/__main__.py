"""Label stored 8-Ks for a topic.

    python -m core.classifier label --topic "core search ad growth" --tickers GOOGL --provider codex
    python -m core.classifier one --accn 0001652044-24-000022 --topic "core search ad growth" --provider codex

Only filings whose text is already in filing_docs are labelled (fetch text with
python -m core.ingest.filing_text). Already-labelled filings are skipped.
"""
import argparse
import asyncio
import json
import logging
from dataclasses import asdict
from datetime import date

import asyncpg

from core.classifier import classify
from core.classifier.batch import filing_text, filings_with_text, label_filings
from core.compiler.llm import get_llm
from core.db import apply_schema, database_url
from core.ingest.filing_text import get_text


async def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("cmd", choices=["label", "one"])
    p.add_argument("--topic", required=True)
    p.add_argument("--provider", choices=["anthropic", "openai", "codex", "claude-cli"])
    p.add_argument("--accn")
    p.add_argument("--tickers", nargs="*")
    p.add_argument("--items", nargs="*")
    p.add_argument("--since", type=date.fromisoformat)
    p.add_argument("--until", type=date.fromisoformat)
    p.add_argument("--limit", type=int)
    p.add_argument("--workers", type=int, default=4)
    a = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    conn = await asyncpg.connect(database_url())
    try:
        await apply_schema(conn)
        if a.cmd == "one":
            cik = await conn.fetchval("SELECT cik FROM filing_docs WHERE accn = $1 LIMIT 1", a.accn)
            text = filing_text(await get_text(conn, cik, a.accn))
            print(json.dumps(asdict(classify(text, a.topic, llm=get_llm(a.provider))), indent=1))
            return
        fs = await filings_with_text(conn, items=a.items, tickers=a.tickers, since=a.since, until=a.until,
                                     limit=a.limit)
        print(f"{len(fs)} filings with text")
        print(await label_filings(conn, fs, a.topic, llm_factory=lambda: get_llm(a.provider), workers=a.workers))
    finally:
        await conn.close()


if __name__ == "__main__":
    asyncio.run(main())
