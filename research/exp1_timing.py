"""Experiment 1: data-timing leakage, NAIVE vs PIT. Plan: research/exp1_plan.md.

    uv run python research/exp1_timing.py run       # backtests (cached per spec and mode)
    uv run python research/exp1_timing.py analyze   # stats, table, chart

Equity curves are cached in research/results/exp1/cache/ (gitignored); the summary,
the table and the chart are committed.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from concurrent.futures import ProcessPoolExecutor
from datetime import date
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core import stats  # noqa: E402
from core.backtest.rules import uses_events  # noqa: E402
from core.compiler.evaluate import load_cases  # noqa: E402
from core.pit import Mode  # noqa: E402

OUT = ROOT / "research/results/exp1"
CACHE = OUT / "cache"
START, END = date(2016, 1, 4), date(2025, 12, 31)
MODES = (Mode.NAIVE, Mode.PIT)


def specs():
    """The 33 pre-registered specs: eval-set golds without event conditions."""
    return [(c.id, c.gold) for c in load_cases() if c.gold is not None and not uses_events(c.gold)]


def _run_one(job) -> str:
    cid, mode = job
    path = CACHE / f"{cid}_{mode.value}.json"
    if path.exists():
        return f"{cid} {mode.value} cached"
    import asyncpg

    from core.backtest import run
    from core.db import database_url
    spec = dict(specs())[cid]

    async def go():
        conn = await asyncpg.connect(database_url())
        try:
            return await run(conn, spec, START, END, mode=mode)
        finally:
            await conn.close()
    r = asyncio.run(go())
    path.write_text(json.dumps({"case": cid, "mode": mode.value, "trades": len(r.trades),
                                "equity": [(d.isoformat(), v) for d, v in r.equity],
                                "notes": dict(r.notes)}))
    return f"{cid} {mode.value}: {len(r.trades)} trades, total {r.total_return():+.1%}"


def run_all(workers: int) -> None:
    CACHE.mkdir(parents=True, exist_ok=True)
    jobs = [(cid, m) for cid, _ in specs() for m in MODES]
    with ProcessPoolExecutor(workers) as ex:
        for msg in ex.map(_run_one, jobs):
            print(msg, flush=True)


def load_curves() -> dict[str, dict[str, dict]]:
    out: dict[str, dict[str, dict]] = {}
    for cid, _ in specs():
        out[cid] = {m.value: json.loads((CACHE / f"{cid}_{m.value}.json").read_text()) for m in MODES}
    return out


def _cagr_gap(a, b):
    return stats.cagr(a) - stats.cagr(b)


def _sharpe_gap(a, b):
    return _safe_sharpe(a) - _safe_sharpe(b)


def _safe_sharpe(a) -> float:
    return stats.sharpe(a) if np.std(a) > 0 else 0.0


def analyze(curves: dict[str, dict[str, dict]], n_boot: int = 2000) -> dict:
    rows, naive_all, pit_all = [], [], []
    for cid, m in curves.items():
        n, p = stats.paired_returns([(d, v) for d, v in m["naive"]["equity"]],
                                    [(d, v) for d, v in m["pit"]["equity"]])
        naive_all.append(n)
        pit_all.append(p)
        flat = np.std(n) == 0 and np.std(p) == 0
        ci_c = None if flat else stats.paired_block_bootstrap(n, p, _cagr_gap, n_boot=n_boot)
        ci_s = None if flat else stats.paired_block_bootstrap(n, p, _sharpe_gap, n_boot=n_boot)
        rows.append({
            "case": cid, "trades_naive": m["naive"]["trades"], "trades_pit": m["pit"]["trades"],
            "cagr_naive": stats.cagr(n), "cagr_pit": stats.cagr(p),
            "sharpe_naive": _safe_sharpe(n), "sharpe_pit": _safe_sharpe(p),
            "mdd_naive": stats.max_drawdown(n), "mdd_pit": stats.max_drawdown(p),
            "cagr_gap": stats.cagr(n) - stats.cagr(p),
            "cagr_gap_lo": ci_c.lo if ci_c else 0.0, "cagr_gap_hi": ci_c.hi if ci_c else 0.0,
            "sharpe_gap": _sharpe_gap(n, p),
            "sharpe_gap_lo": ci_s.lo if ci_s else 0.0, "sharpe_gap_hi": ci_s.hi if ci_s else 0.0,
            "never_traded": m["naive"]["trades"] == 0 and m["pit"]["trades"] == 0,
        })
    L = min(len(x) for x in naive_all)
    agg_n = np.mean([x[-L:] for x in naive_all], axis=0)
    agg_p = np.mean([x[-L:] for x in pit_all], axis=0)
    agg_c = stats.paired_block_bootstrap(agg_n, agg_p, _cagr_gap, n_boot=n_boot)
    agg_s = stats.paired_block_bootstrap(agg_n, agg_p, _sharpe_gap, n_boot=n_boot)
    gaps = [r["cagr_gap"] for r in rows]
    return {
        "window": [str(START), str(END)], "n_specs": len(rows), "rows": rows,
        "aggregate": {"cagr_naive": stats.cagr(agg_n), "cagr_pit": stats.cagr(agg_p),
                      "sharpe_naive": stats.sharpe(agg_n), "sharpe_pit": stats.sharpe(agg_p),
                      "cagr_gap": agg_c.estimate, "cagr_gap_ci": [agg_c.lo, agg_c.hi],
                      "sharpe_gap": agg_s.estimate, "sharpe_gap_ci": [agg_s.lo, agg_s.hi],
                      "share_draws_le_0": agg_c.share_below_zero},
        "positive_gaps": sum(g > 0 for g in gaps), "negative_gaps": sum(g < 0 for g in gaps),
        "median_cagr_gap": float(np.median(gaps)),
        "ci_excludes_zero": sum(1 for r in rows if r["cagr_gap_lo"] > 0 or r["cagr_gap_hi"] < 0),
        "never_traded": [r["case"] for r in rows if r["never_traded"]],
    }


def chart(res: dict, path: Path) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    rows = sorted(res["rows"], key=lambda r: r["cagr_gap"])
    labels = [r["case"] for r in rows] + ["ALL (equal-weight)"]
    est = [r["cagr_gap"] for r in rows] + [res["aggregate"]["cagr_gap"]]
    lo = [r["cagr_gap_lo"] for r in rows] + [res["aggregate"]["cagr_gap_ci"][0]]
    hi = [r["cagr_gap_hi"] for r in rows] + [res["aggregate"]["cagr_gap_ci"][1]]
    y = np.arange(len(labels))
    fig, ax = plt.subplots(figsize=(8, 0.28 * len(labels) + 1.5))
    est_p, lo_p, hi_p = (np.array(v) * 100 for v in (est, lo, hi))
    colors = ["#6b7280"] * len(rows) + ["#1d4ed8"]
    ax.hlines(y, lo_p, hi_p, color=colors, lw=1.5)
    ax.scatter(est_p, y, color=colors, s=[18] * len(rows) + [48], zorder=3)
    ax.axvline(0, color="#111827", lw=0.8)
    ax.set_yticks(y, labels, fontsize=7)
    ax.set_xlabel("CAGR gap, NAIVE minus PIT (percentage points), 95% block-bootstrap CI")
    ax.set_title(f"Experiment 1: data-timing leakage, {res['window'][0][:4]}–{res['window'][1][:4]}", fontsize=10)
    ax.spines[["top", "right"]].set_visible(False)
    fig.tight_layout()
    fig.savefig(path, dpi=150)


def report(res: dict) -> str:
    a = res["aggregate"]
    pp = lambda x: f"{100 * x:+.2f} pp"  # noqa: E731
    lines = ["# Experiment 1: data-timing leakage (NAIVE vs PIT)", "",
             f"{res['n_specs']} specs, {res['window'][0]} to {res['window'][1]}. Plan: `research/exp1_plan.md`.", "",
             "## Primary: equal-weight average of all specs", "",
             f"- CAGR: NAIVE {a['cagr_naive']:.2%}, PIT {a['cagr_pit']:.2%}, gap {pp(a['cagr_gap'])} "
             f"(95% CI {pp(a['cagr_gap_ci'][0])} to {pp(a['cagr_gap_ci'][1])})",
             f"- Sharpe: NAIVE {a['sharpe_naive']:.2f}, PIT {a['sharpe_pit']:.2f}, gap {a['sharpe_gap']:+.2f} "
             f"(95% CI {a['sharpe_gap_ci'][0]:+.2f} to {a['sharpe_gap_ci'][1]:+.2f})",
             f"- Specs with NAIVE > PIT: {res['positive_gaps']} of {res['n_specs']} "
             f"(NAIVE < PIT: {res['negative_gaps']}); median gap {pp(res['median_cagr_gap'])}; "
             f"CI excludes 0 for {res['ci_excludes_zero']}.",
             f"- Never traded in either mode: {', '.join(res['never_traded']) or 'none'}.", "",
             "![CAGR gap](cagr_gap.png)", "", "## Per spec", "",
             "| spec | trades N/P | CAGR NAIVE | CAGR PIT | gap (95% CI) | Sharpe N/P |", "|---|---|---|---|---|---|"]
    for r in sorted(res["rows"], key=lambda r: -r["cagr_gap"]):
        lines.append(f"| {r['case']} | {r['trades_naive']}/{r['trades_pit']} | {r['cagr_naive']:.2%} | "
                     f"{r['cagr_pit']:.2%} | {pp(r['cagr_gap'])} ({pp(r['cagr_gap_lo'])}, {pp(r['cagr_gap_hi'])}) | "
                     f"{r['sharpe_naive']:.2f}/{r['sharpe_pit']:.2f} |")
    return "\n".join(lines) + "\n"


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("cmd", choices=["run", "analyze"])
    p.add_argument("--workers", type=int, default=4)
    a = p.parse_args()
    if a.cmd == "run":
        run_all(a.workers)
        return
    res = analyze(load_curves())
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "summary.json").write_text(json.dumps(res, indent=1))
    chart(res, OUT / "cagr_gap.png")
    (OUT / "report.md").write_text(report(res))
    print(report(res))


if __name__ == "__main__":
    main()
