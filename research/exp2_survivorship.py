"""Experiment 2: survivorship, current vs historical membership. Plan: research/exp2_plan.md.

    uv run python research/exp2_survivorship.py run
    uv run python research/exp2_survivorship.py analyze

Reuses Experiment 1's PIT runs where the spec and membership are identical.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "research"))

import exp1_timing as e1  # noqa: E402

from core.pit import Mode  # noqa: E402
from core.spec import Strategy  # noqa: E402

OUT = ROOT / "research/results/exp2"
CACHE = OUT / "cache"
ARMS = ("current", "historical")
BASELINE = "index_equal_weight"


def specs() -> list[tuple[str, Strategy]]:
    golds = [(cid, s) for cid, s in e1.specs() if s.universe.kind == "sp500"]
    base = Strategy.model_validate({
        "name": BASELINE, "description": "every priced member, equal weight",
        "universe": {"kind": "sp500"}, "entry": [{"metric": "return_1m", "op": ">", "value": -1.0}],
        "sizing": {"method": "equal_weight", "max_positions": 500}})
    return golds + [(BASELINE, base)]


def with_membership(s: Strategy, m: str) -> Strategy:
    return s.model_copy(update={"universe": s.universe.model_copy(update={"membership": m})})


def _run_one(job) -> str:
    cid, arm = job
    path = CACHE / f"{cid}_{arm}.json"
    if path.exists():
        return f"{cid} {arm} cached"
    spec = with_membership(dict(specs())[cid], arm)
    reuse = e1.CACHE / f"{cid}_pit.json"
    if reuse.exists() and dict(e1.specs()).get(cid) is not None and dict(e1.specs())[cid].universe.membership == arm:
        shutil.copy(reuse, path)
        return f"{cid} {arm}: reused Experiment 1 PIT run"
    import asyncpg

    from core.backtest import run
    from core.db import database_url

    async def go():
        conn = await asyncpg.connect(database_url())
        try:
            return await run(conn, spec, e1.START, e1.END, mode=Mode.PIT)
        finally:
            await conn.close()
    r = asyncio.run(go())
    path.write_text(json.dumps({"case": cid, "mode": arm, "trades": len(r.trades),
                                "equity": [(d.isoformat(), v) for d, v in r.equity], "notes": dict(r.notes)}))
    return f"{cid} {arm}: {len(r.trades)} trades, total {r.total_return():+.1%}"


def run_all(workers: int) -> None:
    CACHE.mkdir(parents=True, exist_ok=True)
    jobs = [(cid, a) for cid, _ in specs() for a in ARMS]
    with ProcessPoolExecutor(workers) as ex:
        for msg in ex.map(_run_one, jobs):
            print(msg, flush=True)


def load(arm_ids) -> dict:
    out = {}
    for cid in arm_ids:
        c = {a: json.loads((CACHE / f"{cid}_{a}.json").read_text()) for a in ARMS}
        # e1.analyze compares "naive" against "pit"; here current against historical.
        out[cid] = {"naive": c["current"], "pit": c["historical"]}
    return out


def unresolved(cid: str) -> dict:
    n = json.loads((CACHE / f"{cid}_historical.json").read_text())["notes"]
    return {k: v for k, v in n.items() if "unresolved" in k or "member" in k}


def report(res: dict, base: dict, notes: dict) -> str:
    md = e1.report(res)
    md = (md.replace("# Experiment 1: data-timing leakage (NAIVE vs PIT)", "# Experiment 2: survivorship (current vs historical membership)")
            .replace("research/exp1_plan.md", "research/exp2_plan.md")
            .replace("NAIVE > PIT", "current > historical").replace("NAIVE < PIT", "current < historical")
            .replace("NAIVE", "current").replace("PIT", "historical")
            .replace("trades N/P", "trades cur/hist").replace("Sharpe N/P", "Sharpe cur/hist"))
    b = base["rows"][0]
    extra = ["", "## Index baseline (every priced member, equal weight)", "",
             f"- CAGR current {b['cagr_naive']:.2%}, historical {b['cagr_pit']:.2%}, gap "
             f"{100 * b['cagr_gap']:+.2f} pp (95% CI {100 * b['cagr_gap_lo']:+.2f} to {100 * b['cagr_gap_hi']:+.2f} pp)",
             f"- Sharpe current {b['sharpe_naive']:.2f}, historical {b['sharpe_pit']:.2f}",
             "", "## Data gap (lower-bound caveat)", "",
             f"Historical arm, index baseline run notes: `{json.dumps(notes)}`. Leavers without free prices "
             "can't be held in the historical arm, which biases it upward, so the gaps above understate "
             "survivorship."]
    return md + "\n".join(extra) + "\n"


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("cmd", choices=["run", "analyze"])
    p.add_argument("--workers", type=int, default=3)
    a = p.parse_args()
    if a.cmd == "run":
        run_all(a.workers)
        return
    golds = [cid for cid, _ in specs() if cid != BASELINE]
    res = e1.analyze(load(golds))
    base = e1.analyze(load([BASELINE]))
    notes = unresolved(BASELINE)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "summary.json").write_text(json.dumps({"golds": res, "baseline": base, "notes": notes}, indent=1))
    e1.chart(res, OUT / "cagr_gap.png")
    import matplotlib.pyplot as plt
    ax = plt.gcf().axes[0]
    ax.set_xlabel("CAGR gap, current minus historical membership (pp), 95% block-bootstrap CI")
    ax.set_title("Experiment 2: survivorship, 2016–2025", fontsize=10)
    plt.gcf().savefig(OUT / "cagr_gap.png", dpi=150)
    md = report(res, base, notes)
    (OUT / "report.md").write_text(md)
    print(md)


if __name__ == "__main__":
    main()
