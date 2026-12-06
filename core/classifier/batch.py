"""Label many filings for one topic, resumably: rows already in filing_labels are skipped.

LLM calls run in a thread pool (the providers are synchronous); results are saved as
they come back, so an interrupted run (or a usage limit) loses nothing.
"""
from __future__ import annotations

import asyncio
import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime
from typing import Callable

import asyncpg

from core.classifier import ALL, Defences, Result, classify
from core.classifier.store import save
from core.compiler.llm import LLMUsageLimit, describe
from core.ingest.filing_text import get_text

log = logging.getLogger("asof.classifier")


@dataclass(frozen=True)
class Filing:
    cik: int
    accn: str
    ticker: str
    filed: date
    accepted_at: datetime | None


def filing_text(docs: dict[str, str]) -> str:
    """8-K body first, then exhibits, each under its document type."""
    order = sorted(docs, key=lambda t: (not t.upper().startswith("8-K"), t))
    return "\n\n".join(f"[{t}]\n{docs[t].strip()}" for t in order if docs[t].strip())


async def filings_with_text(conn: asyncpg.Connection, *, items: list[str] | None = None,
                            tickers: list[str] | None = None, since: date | None = None,
                            until: date | None = None, limit: int | None = None) -> list[Filing]:
    rows = await conn.fetch(
        """SELECT DISTINCT ON (m.accn) m.cik, m.accn, m.ticker, m.filed, m.accepted_at FROM member_8k m
           WHERE EXISTS (SELECT 1 FROM filing_docs d WHERE d.cik = m.cik AND d.accn = m.accn)
             AND ($1::text[] IS NULL OR string_to_array(coalesce(m.items, ''), ',') && $1)
             AND ($2::text[] IS NULL OR m.ticker = ANY($2))
             AND ($3::date IS NULL OR m.filed >= $3) AND ($4::date IS NULL OR m.filed <= $4)
           ORDER BY m.accn LIMIT $5""", items, tickers, since, until, limit)
    return sorted((Filing(r["cik"], r["accn"], r["ticker"], r["filed"], r["accepted_at"]) for r in rows),
                  key=lambda f: (f.filed, f.accn))


async def label_filings(conn: asyncpg.Connection, filings: list[Filing], topic: str, *, llm_factory: Callable,
                        defences: Defences = ALL, variant: str | None = None,
                        transform: Callable[[str, Filing], str] | None = None, workers: int = 4) -> dict[str, int]:
    """Classify each filing for `topic` and store the result. `transform` rewrites the text
    first (T20's masking); `variant` names the prompt variant in the table."""
    probe = llm_factory()
    provider, model = describe(probe)
    variant = variant or defences.name
    done = {r["accn"] for r in await conn.fetch(
        "SELECT accn FROM filing_labels WHERE topic = $1 AND variant = $2 AND provider = $3 AND model = $4",
        topic, variant, provider, model)}
    todo = [f for f in filings if f.accn not in done]
    counts = {"skipped": len(filings) - len(todo), "labelled": 0, "discarded": 0, "failed": 0}
    if not todo:
        return counts
    texts = {}
    for f in todo:
        t = filing_text(await get_text(conn, f.cik, f.accn))
        texts[f.accn] = transform(t, f) if transform else t

    import threading
    local = threading.local()

    def one(f: Filing) -> Result:
        if not hasattr(local, "llm"):
            local.llm = llm_factory()
        return classify(texts[f.accn], topic, llm=local.llm, defences=defences)

    loop = asyncio.get_running_loop()
    with ThreadPoolExecutor(workers) as ex:
        futures = {f.accn: loop.run_in_executor(ex, one, f) for f in todo}
        for f in todo:
            try:
                r = await futures[f.accn]
            except LLMUsageLimit as e:
                log.warning("usage limit; stopping. %s", e)
                for fut in futures.values():
                    fut.cancel()
                counts["usage_limited"] = 1
                break
            if r.status == "failed":
                counts["failed"] += 1   # not saved: a failed call should be retried next run
                log.warning("%s %s failed: %s", f.ticker, f.accn, r.detail)
                continue
            await save(conn, cik=f.cik, accn=f.accn, topic=topic, variant=variant, provider=provider,
                       model=model, result=r, visible_at=f.accepted_at, filed=f.filed)
            counts["labelled" if r.label else "discarded"] += 1
            log.info("%s %s %s -> %s (%s)", f.ticker, f.filed, f.accn, r.label, r.status)
    return counts
