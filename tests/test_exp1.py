"""Experiment 1 analysis on synthetic equity curves (no database)."""
import sys
from datetime import date, timedelta
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "research"))
import exp1_timing as e1  # noqa: E402


def curve(returns, trades=10):
    v, out, d = 1_000_000.0, [], date(2016, 1, 4)
    out.append((d.isoformat(), v))
    for r in returns:
        d += timedelta(days=1)
        v *= 1 + r
        out.append((d.isoformat(), v))
    return {"equity": out, "trades": trades}


def test_specs_are_the_33_preregistered_golds():
    ids = [cid for cid, _ in e1.specs()]
    assert len(ids) == 33
    assert "p03_googl_meta_thesis" not in ids and "p25_dividend_event" not in ids   # event conditions


def test_analyze_finds_a_naive_advantage_and_handles_flat_specs():
    rng = np.random.default_rng(1)
    base = rng.normal(0.0003, 0.01, 750)
    curves = {
        "leaky": {"naive": curve(base + 0.0004), "pit": curve(base)},
        "same": {"naive": curve(base), "pit": curve(base)},
        "idle": {"naive": curve(np.zeros(750), 0), "pit": curve(np.zeros(750), 0)},
    }
    res = e1.analyze(curves, n_boot=200)
    rows = {r["case"]: r for r in res["rows"]}
    assert rows["leaky"]["cagr_gap"] > 0.05 and rows["leaky"]["cagr_gap_lo"] > 0
    assert rows["same"]["cagr_gap"] == 0
    assert rows["idle"]["never_traded"] and res["never_traded"] == ["idle"]
    assert res["positive_gaps"] == 1 and res["aggregate"]["cagr_gap"] > 0
    assert "| leaky |" in e1.report(res)
