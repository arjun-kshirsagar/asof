"""Load historical S&P 500 membership.

    python -m core.ingest.sp500

Source: github.com/fja05680/sp500 (MIT), full-membership snapshots at each change
date, pinned to a commit for reproducibility. Bump SOURCE_COMMIT deliberately.
"""
from __future__ import annotations

import asyncio
import logging
from urllib.parse import quote

import httpx

from core.db import apply_schema, create_pool
from core.universe import parse_snapshots, replace_membership, snapshots_to_intervals

log = logging.getLogger("asof.sp500")

SOURCE_COMMIT = "a2430f2af0c79ddf0748e91de11bdeb1616ab5a7"
SOURCE_FILE = "S&P 500 Historical Components & Changes (Updated).csv"
SOURCE_URL = f"https://raw.githubusercontent.com/fja05680/sp500/{SOURCE_COMMIT}/{quote(SOURCE_FILE)}"
# Sanity bounds: the index has ~500 members (a few over 500 due to dual share classes).
MIN_MEMBERS, MAX_MEMBERS = 480, 510


async def run() -> None:
    async with httpx.AsyncClient(timeout=60, follow_redirects=True) as http:
        r = await http.get(SOURCE_URL)
        r.raise_for_status()
    snaps = parse_snapshots(r.text)
    bad = [(d, len(m)) for d, m in snaps if not MIN_MEMBERS <= len(m) <= MAX_MEMBERS]
    if bad:
        raise ValueError(f"snapshots with implausible member counts: {bad[:5]}")
    intervals = snapshots_to_intervals(snaps)
    pool = await create_pool(max_size=1)
    try:
        async with pool.acquire() as conn:
            await apply_schema(conn)
            n = await replace_membership(conn, "sp500", intervals, f"fja05680/sp500@{SOURCE_COMMIT[:7]}")
    finally:
        await pool.close()
    log.info("loaded %d intervals from %d snapshots (%s..%s)", n, len(snaps), snaps[0][0], snaps[-1][0])


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    asyncio.run(run())
