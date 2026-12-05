"""Share of index members with each metric available, on a few dates.

    python -m core.metrics.coverage            # writes data/coverage/metrics.csv

A metric with low coverage silently shrinks a strategy's universe (a condition on a
missing metric is false), so check this before writing specs on a metric.
"""
from __future__ import annotations

import asyncio
import csv
from datetime import date
from pathlib import Path

from core.db import create_pool
from core.metrics import COMPUTED, evaluate
from core.universe import universe_as_of

DATES = [date(2016, 6, 1), date(2018, 6, 1), date(2020, 6, 1), date(2022, 6, 1), date(2025, 6, 2)]
OUT = Path(__file__).resolve().parents[2] / "data/coverage/metrics.csv"

MEMBERS_SQL = """
SELECT t.ticker, tc.cik, ps.symbol FROM unnest($1::text[]) t(ticker)
LEFT JOIN ticker_cik tc ON tc.ticker = t.ticker AND tc.start_date <= $2
     AND (tc.end_date IS NULL OR tc.end_date > $2)
LEFT JOIN price_series ps ON ps.ticker = t.ticker AND ps.membership_start <= $2
     AND (ps.membership_end IS NULL OR ps.membership_end > $2) AND ps.status IN ('ok', 'partial')
"""


async def coverage(dates=DATES, concurrency: int = 8) -> list[dict]:
    pool = await create_pool(max_size=concurrency)
    out = []
    try:
        for d in dates:
            async with pool.acquire() as c:
                rows = await c.fetch(MEMBERS_SQL, await universe_as_of(c, d), d)
            sem = asyncio.Semaphore(concurrency)

            async def one(r):
                if r["cik"] is None:
                    return None
                async with sem, pool.acquire() as c:
                    return await evaluate(c, r["cik"], r["symbol"], d)

            snaps = await asyncio.gather(*(one(r) for r in rows))
            for m in sorted(COMPUTED):
                have = sum(1 for s in snaps if s is not None and s.value(m) is not None)
                out.append({"date": d, "metric": m, "members": len(rows), "available": have,
                            "coverage": round(have / len(rows), 3)})
    finally:
        await pool.close()
    return out


def main() -> None:
    rows = asyncio.run(coverage())
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    by_metric: dict[str, list[float]] = {}
    for r in rows:
        by_metric.setdefault(r["metric"], []).append(r["coverage"])
    print(f"wrote {OUT}")
    for m, cs in sorted(by_metric.items(), key=lambda kv: min(kv[1])):
        print(f"  {m:24} " + "  ".join(f"{c:6.1%}" for c in cs))


if __name__ == "__main__":
    main()
