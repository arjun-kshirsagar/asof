"""Universe coverage report: for every index-membership interval in 2015-2025, can we
backtest it? Joins the ticker->CIK mapping, fundamentals and prices.

    python -m core.coverage      # writes data/coverage/universe.csv and prints a summary

Fundamentals coverage is the share of quarterly checkpoints in the interval with a
net-income fact filed within 120 days, computed per CIK segment. The summary splits
intervals by whether the company was still in the index at the end of the window,
because the gap between the two groups is the survivorship problem in miniature.
"""
from __future__ import annotations

import asyncio
import csv
from collections import defaultdict
from datetime import date
from pathlib import Path

from core.concepts import CONCEPTS
from core.db import create_pool
from core.tickers import WINDOW, _checkpoints, _near

ROOT = Path(__file__).resolve().parents[1]
REPORT = ROOT / "data" / "coverage" / "universe.csv"
USABLE_FUNDAMENTALS = 0.9


async def build() -> list[dict]:
    pool = await create_pool(max_size=2)
    try:
        async with pool.acquire() as conn:
            segs = await conn.fetch(
                "SELECT ticker, membership_start, start_date, end_date, cik, status FROM ticker_cik ORDER BY ticker, start_date")
            members = {(r["ticker"], r["start_date"]): r["end_date"] for r in await conn.fetch(
                "SELECT ticker, start_date, end_date FROM index_membership WHERE index_name = 'sp500'")}
            filed = defaultdict(list)
            for r in await conn.fetch(
                """SELECT cik, array_agg(DISTINCT filed ORDER BY filed) AS d FROM facts
                   WHERE concept = ANY($1::text[]) AND unit = 'USD' GROUP BY cik""", CONCEPTS["net_income"]):
                filed[r["cik"]] = r["d"]
            prices = {(r["ticker"], r["membership_start"]): r for r in await conn.fetch(
                "SELECT * FROM price_series")}
    finally:
        await pool.close()

    by_iv = defaultdict(list)
    for s in segs:
        by_iv[(s["ticker"], s["membership_start"])].append(s)
    out = []
    for (ticker, mstart), ss in sorted(by_iv.items()):
        mend = members.get((ticker, mstart))
        checks = _checkpoints(mstart, mend)
        hit = 0
        for c in checks:
            seg = next((s for s in ss if s["start_date"] <= c and (s["end_date"] is None or c < s["end_date"])), ss[-1])
            hit += bool(seg["cik"]) and _near(filed.get(seg["cik"], []), c)
        fcov = hit / len(checks) if checks else 1.0
        p = prices.get((ticker, mstart))
        price_ok = p is not None and p["status"] == "ok"
        out.append({
            "ticker": ticker, "membership_start": mstart, "membership_end": mend or "",
            "left_index": bool(mend and mend <= WINDOW[1]),
            "mapping": ss[0]["status"], "ciks": " ".join(str(s["cik"] or "-") for s in ss),
            "fundamentals_coverage": round(fcov, 3),
            "price_status": p["status"] if p else "none", "price_symbol": (p["symbol"] if p else "") or "",
            "price_coverage": "" if not p or p["coverage"] is None else round(p["coverage"], 3),
            "usable": fcov >= USABLE_FUNDAMENTALS and price_ok,
            "review": (p["review"] if p else "") or "",
        })
    return out


def summarize(rows: list[dict]) -> str:
    lines = []
    for label, grp in (("all", rows), ("in index at end of 2025", [r for r in rows if not r["left_index"]]),
                       ("left the index 2015-2025", [r for r in rows if r["left_index"]])):
        n = len(grp)
        f = sum(r["fundamentals_coverage"] >= USABLE_FUNDAMENTALS for r in grp)
        p = sum(r["price_status"] == "ok" for r in grp)
        u = sum(r["usable"] for r in grp)
        lines.append(f"{label:26} {n:4} intervals | fundamentals {f:4} ({f/n:5.1%}) | prices {p:4} ({p/n:5.1%}) | usable {u:4} ({u/n:5.1%})")
    return "\n".join(lines)


def main() -> None:
    rows = asyncio.run(build())
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    with REPORT.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    print(summarize(rows))
    print(f"-> {REPORT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
