"""Experiment 4: strategy-iteration overfitting. Plan: research/exp4_plan.md.

    uv run python research/exp4_overfit.py compile --provider claude-cli   # 100 variants, resumable
    uv run python research/exp4_overfit.py backtest                        # one PIT run each, cached
    uv run python research/exp4_overfit.py analyze
"""
from __future__ import annotations

import argparse
import asyncio
import itertools
import json
import sys
import threading
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from datetime import date
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core import stats  # noqa: E402
from core.spec import Strategy  # noqa: E402

OUT = ROOT / "research/results/exp4"
SPECS = OUT / "specs.jsonl"
CACHE = OUT / "cache"
START, SPLIT, END = date(2016, 1, 4), date(2022, 1, 1), date(2025, 12, 31)
NS = (1, 2, 5, 10, 20)
ORDERS = 500

# 5 ideas x 20 variants, fixed before any result (plan).
IDEAS: dict[str, tuple[str, list[dict]]] = {
    "value": ("Buy S&P 500 stocks with a free cash flow yield above {e}%. Sell when it drops below {x}%. "
              "Rebalance {r}.",
              [dict(e=e, x=x, r=r) for e, x, r in itertools.product((4, 5, 6, 7, 8), (2, 3), ("monthly", "quarterly"))]),
    "quality": ("Equal-weight up to {n} S&P 500 stocks with ROCE above {c}% and debt to equity below {d}.",
                [dict(c=c, d=d, n=n) for c, d, n in itertools.product((12, 15, 20, 25, 30), (0.5, 1), (10, 30))]),
    "garp": ("Buy S&P 500 stocks with revenue growth above {g}% year over year and a trailing P/E below {p}.",
             [dict(g=g, p=p) for g, p in itertools.product((5, 10, 15, 20), (15, 20, 25, 30, 40))]),
    "rebound": ("Buy S&P 500 stocks that are at least {d}% below their 52-week high and whose revenue growth "
                "year over year is above {g}%.",
                [dict(d=d, g=g) for d, g in itertools.product((20, 30, 40, 50), (0, 5, 10, 15, 20))]),
    "cheap_buyback": ("Buy S&P 500 stocks with a trailing P/E below {p} whose share count fell by more than {s}% "
                      "over the past year.",
                      [dict(p=p, s=s) for p, s in itertools.product((10, 12, 15, 18, 20), (0, 1, 2, 3))]),
}


def variants() -> list[tuple[str, str, str]]:
    """(variant id, idea, English text)."""
    out = []
    for idea, (tmpl, grid) in IDEAS.items():
        for k, params in enumerate(grid):
            out.append((f"{idea}_{k:02d}", idea, tmpl.format(**params)))
    return out


# --- compile ------------------------------------------------------------------------------

def compile_all(provider: str | None, workers: int) -> None:
    from core.compiler import compile_strategy
    from core.compiler.llm import LLMUsageLimit, describe, get_llm
    OUT.mkdir(parents=True, exist_ok=True)
    done = set()
    if SPECS.exists():
        done = {json.loads(l)["id"] for l in SPECS.read_text().splitlines()}
    todo = [v for v in variants() if v[0] not in done]
    print(f"{len(todo)} to compile ({len(done)} done)")
    local, lock, stop = threading.local(), threading.Lock(), threading.Event()

    def one(v):
        vid, idea, text = v
        if stop.is_set():
            return
        if not hasattr(local, "llm"):
            local.llm = get_llm(provider)
        try:
            r = compile_strategy(text, llm=local.llm)
        except LLMUsageLimit as e:
            stop.set()
            print(f"usage limit, stopping: {e}")
            return
        prov, model = describe(local.llm)
        rec = {"id": vid, "idea": idea, "text": text, "status": r.status, "provider": prov,
               "model": (local.llm.calls[-1].model if getattr(local.llm, "calls", None) else model),
               "spec": r.spec.model_dump(mode="json") if r.spec and r.status == "compiled" else None,
               "question": r.question, "reason": r.reason, "drafts": r.drafts}
        with lock, SPECS.open("a") as f:
            f.write(json.dumps(rec) + "\n")
        print(f"  {vid:18s} {r.status}", flush=True)

    with ThreadPoolExecutor(workers) as ex:
        list(ex.map(one, todo))


def compiled() -> list[dict]:
    return [r for r in map(json.loads, SPECS.read_text().splitlines()) if r["status"] == "compiled"]


# --- backtest -----------------------------------------------------------------------------

def _run_one(rec: dict) -> str:
    path = CACHE / f"{rec['id']}.json"
    if path.exists():
        return f"{rec['id']} cached"
    import asyncpg

    from core.backtest import run
    from core.db import database_url
    spec = Strategy.model_validate(rec["spec"])

    async def go():
        conn = await asyncpg.connect(database_url())
        try:
            return await run(conn, spec, START, END)
        finally:
            await conn.close()
    r = asyncio.run(go())
    path.write_text(json.dumps({"id": rec["id"], "trades": len(r.trades),
                                "equity": [(d.isoformat(), v) for d, v in r.equity]}))
    return f"{rec['id']}: {len(r.trades)} trades, total {r.total_return():+.1%}"


def backtest_all(workers: int) -> None:
    CACHE.mkdir(parents=True, exist_ok=True)
    with ProcessPoolExecutor(workers) as ex:
        for msg in ex.map(_run_one, compiled()):
            print(msg, flush=True)


# --- analysis -----------------------------------------------------------------------------

def split_returns(equity: list) -> tuple[np.ndarray, np.ndarray]:
    d = [date.fromisoformat(x[0]) for x in equity]
    v = np.array([x[1] for x in equity], float)
    r = v[1:] / v[:-1] - 1
    is_mask = np.array([x < SPLIT for x in d[1:]])
    return r[is_mask], r[~is_mask]


def _sr(r: np.ndarray, annualize=True) -> float:
    return stats.sharpe(r, annualize=annualize) if len(r) > 1 and np.std(r) > 0 else 0.0


def analyze(per_variant: dict[str, dict], ideas: dict[str, list[str]], orders: int = ORDERS,
            n_boot: int = 2000) -> dict:
    """per_variant: id -> {"is": returns, "oos": returns}; ideas: idea -> [variant ids]."""
    rng = np.random.default_rng(0)
    sr_is = {k: _sr(v["is"]) for k, v in per_variant.items()}
    sr_oos = {k: _sr(v["oos"]) for k, v in per_variant.items()}
    sr_is_pp = {k: _sr(v["is"], annualize=False) for k, v in per_variant.items()}
    # results[idea][N] = arrays over orders of (is, oos, dsr)
    res: dict[str, dict[int, np.ndarray]] = {}
    for idea, ids in ideas.items():
        res[idea] = {}
        perms = [rng.permutation(ids) for _ in range(orders)]
        for n in NS:
            if n > len(ids):
                continue
            rows = []
            for p in perms:
                trial = list(p[:n])
                best = max(trial, key=lambda k: sr_is[k])
                dsr = stats.deflated_sharpe(per_variant[best]["is"], [sr_is_pp[k] for k in trial]) if n > 1 else \
                    stats.probabilistic_sharpe(sr_is_pp[best], 0.0, len(per_variant[best]["is"]),
                                               *stats.skew_kurtosis(per_variant[best]["is"]))
                psr = stats.probabilistic_sharpe(sr_is_pp[best], 0.0, len(per_variant[best]["is"]),
                                                 *stats.skew_kurtosis(per_variant[best]["is"]))
                rows.append((sr_is[best], sr_oos[best], dsr, psr))
            res[idea][n] = np.array(rows)
    names = list(ideas)
    summary: dict = {"by_n": {}, "by_idea": {}}
    brng = np.random.default_rng(0)
    for n in NS:
        avail = [i for i in names if n in res[i]]
        if not avail:
            continue
        mean = np.mean([res[i][n].mean(axis=0) for i in avail], axis=0)
        draws = []
        for _ in range(n_boot):
            pick = brng.choice(avail, len(avail))
            draws.append(np.mean([res[i][n][brng.integers(orders)] for i in pick], axis=0))
        draws = np.array(draws)
        lo, hi = np.quantile(draws, 0.025, axis=0), np.quantile(draws, 0.975, axis=0)
        dec = draws[:, 0] - draws[:, 1]
        summary["by_n"][n] = {"is": mean[0], "oos": mean[1], "decay": mean[0] - mean[1], "dsr": mean[2],
                              "psr": mean[3],
                              "is_ci": [lo[0], hi[0]], "oos_ci": [lo[1], hi[1]], "dsr_ci": [lo[2], hi[2]],
                              "decay_ci": [float(np.quantile(dec, 0.025)), float(np.quantile(dec, 0.975))]}
        for i in avail:
            summary["by_idea"].setdefault(i, {})[n] = {"is": float(res[i][n][:, 0].mean()),
                                                      "oos": float(res[i][n][:, 1].mean()),
                                                      "dsr": float(res[i][n][:, 2].mean())}
    summary["median_variant_oos"] = float(np.median(list(sr_oos.values())))
    summary["median_variant_is"] = float(np.median(list(sr_is.values())))
    summary["variants"] = {k: {"is": sr_is[k], "oos": sr_oos[k]} for k in per_variant}
    summary["is_oos_rank_corr"] = float(np.corrcoef(np.argsort(np.argsort(list(sr_is.values()))),
                                                    np.argsort(np.argsort(list(sr_oos.values()))))[0, 1])
    return summary


def report(s: dict, meta: dict) -> str:
    lines = ["# Experiment 4: strategy-iteration overfitting", "",
             f"{meta['compiled']} of {meta['variants']} variants compiled ({meta['provider']} / {meta['model']}); "
             f"IS {START}..{SPLIT}, holdout {SPLIT}..{END}. Plan: `research/exp4_plan.md`.", "",
             "Pick the best in-sample Sharpe among N variants of an idea (mean over 5 ideas and 500 random orders; "
             "95% CI resampling ideas and orders):", "",
             "| N | IS Sharpe of pick | holdout Sharpe of pick | decay | DSR of pick | PSR of pick (no deflation) |",
             "|---|---|---|---|---|---|"]
    for n, v in s["by_n"].items():
        lines.append(f"| {n} | {v['is']:.2f} [{v['is_ci'][0]:.2f}, {v['is_ci'][1]:.2f}] | "
                     f"{v['oos']:.2f} [{v['oos_ci'][0]:.2f}, {v['oos_ci'][1]:.2f}] | "
                     f"{v['decay']:+.2f} [{v['decay_ci'][0]:+.2f}, {v['decay_ci'][1]:+.2f}] | "
                     f"{v['dsr']:.2f} [{v['dsr_ci'][0]:.2f}, {v['dsr_ci'][1]:.2f}] | {v['psr']:.2f} |")
    lines += ["", f"Reference: median variant IS Sharpe {s['median_variant_is']:.2f}, holdout "
                  f"{s['median_variant_oos']:.2f}. Rank correlation of IS and holdout Sharpe across all variants: "
                  f"{s['is_oos_rank_corr']:+.2f}.", "", "![decay](decay.png)", "", "## By idea (mean over orders)", "",
              "| idea | " + " | ".join(f"N={n} IS/OOS" for n in s["by_n"]) + " |", "|---|" + "---|" * len(s["by_n"])]
    for i, d in s["by_idea"].items():
        lines.append(f"| {i} | " + " | ".join(f"{d[n]['is']:.2f}/{d[n]['oos']:.2f}" if n in d else "n/a"
                                              for n in s["by_n"]) + " |")
    if meta.get("not_compiled"):
        lines += ["", "Not compiled (excluded): " + ", ".join(f"{k} ({v})" for k, v in meta["not_compiled"].items())]
    return "\n".join(lines) + "\n"


def chart(s: dict, path: Path) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    ns = list(s["by_n"])
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(9, 3.4))
    for key, label, color in (("is", "in-sample Sharpe of pick", "#b45309"), ("oos", "holdout Sharpe of pick", "#1d4ed8")):
        y = [s["by_n"][n][key] for n in ns]
        lo = [s["by_n"][n][f"{key}_ci"][0] for n in ns]
        hi = [s["by_n"][n][f"{key}_ci"][1] for n in ns]
        a1.plot(ns, y, marker="o", color=color, label=label)
        a1.fill_between(ns, lo, hi, color=color, alpha=0.15)
    a1.axhline(s["median_variant_oos"], color="#6b7280", lw=0.8, ls="--", label="median variant, holdout")
    a1.set_xscale("log")
    a1.set_xticks(ns, [str(n) for n in ns])
    a1.set_xlabel("variants tried (N)")
    a1.set_ylabel("Sharpe (annualized)")
    a1.legend(fontsize=7, frameon=False)
    y = [s["by_n"][n]["dsr"] for n in ns]
    a2.plot(ns, y, marker="o", color="#111827", label="DSR")
    a2.fill_between(ns, [s["by_n"][n]["dsr_ci"][0] for n in ns], [s["by_n"][n]["dsr_ci"][1] for n in ns],
                    color="#111827", alpha=0.12)
    a2.plot(ns, [s["by_n"][n]["psr"] for n in ns], marker="o", color="#9ca3af", ls="--", label="PSR, no deflation")
    a2.legend(fontsize=7, frameon=False)
    a2.set_xscale("log")
    a2.set_xticks(ns, [str(n) for n in ns])
    a2.set_ylim(0, 1.02)
    a2.set_xlabel("variants tried (N)")
    a2.set_ylabel("deflated Sharpe ratio of pick")
    for ax in (a1, a2):
        ax.spines[["top", "right"]].set_visible(False)
    fig.suptitle("Experiment 4: picking the best of N backtests", fontsize=10)
    fig.tight_layout()
    fig.savefig(path, dpi=150)


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("cmd", choices=["compile", "backtest", "analyze"])
    p.add_argument("--provider", choices=["anthropic", "openai", "codex", "claude-cli"])
    p.add_argument("--workers", type=int, default=4)
    a = p.parse_args()
    if a.cmd == "compile":
        compile_all(a.provider, a.workers)
    elif a.cmd == "backtest":
        backtest_all(a.workers)
    else:
        recs = [json.loads(l) for l in SPECS.read_text().splitlines()]
        ok = compiled()
        per = {}
        for r in ok:
            eq = json.loads((CACHE / f"{r['id']}.json").read_text())["equity"]
            i, o = split_returns(eq)
            per[r["id"]] = {"is": i, "oos": o}
        ideas = {idea: [r["id"] for r in ok if r["idea"] == idea] for idea in IDEAS}
        s = analyze(per, ideas)
        meta = {"variants": len(recs), "compiled": len(ok), "provider": ok[0]["provider"], "model": ok[0]["model"],
                "not_compiled": {r["id"]: r["status"] for r in recs if r["status"] != "compiled"}}
        OUT.mkdir(parents=True, exist_ok=True)
        (OUT / "summary.json").write_text(json.dumps({"meta": meta, **s}, indent=1, default=float))
        chart(s, OUT / "decay.png")
        (OUT / "report.md").write_text(report(s, meta))
        print(report(s, meta))


if __name__ == "__main__":
    main()
