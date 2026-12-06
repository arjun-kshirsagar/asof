"""Experiment 4 set-up and analysis on synthetic returns (no LLM, no database)."""
import sys
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "research"))
import exp4_overfit as e4  # noqa: E402


def test_five_ideas_of_twenty_unique_variants():
    v = e4.variants()
    assert Counter(i for _, i, _ in v) == {k: 20 for k in e4.IDEAS}
    assert len({t for _, _, t in v}) == 100 and all("{" not in t for _, _, t in v)


def test_split_is_at_the_holdout_date():
    d0 = date(2021, 12, 28)
    eq = [((d0 + timedelta(days=k)).isoformat(), 100.0 + k) for k in range(10)]
    i, o = e4.split_returns(eq)
    assert len(i) == 3 and len(o) == 6      # returns dated 12-29..12-31 vs 2022-01-01 onwards


def test_selection_overfits_pure_noise():
    # 2 ideas x 20 variants of pure noise: picking the best IS Sharpe must not carry over.
    rng = np.random.default_rng(5)
    per = {f"{i}_{k}": {"is": rng.normal(0, 0.01, 1500), "oos": rng.normal(0, 0.01, 1000)}
           for i in ("a", "b") for k in range(20)}
    ideas = {i: [f"{i}_{k}" for k in range(20)] for i in ("a", "b")}
    s = e4.analyze(per, ideas, orders=60, n_boot=200)
    assert s["by_n"][20]["is"] > s["by_n"][1]["is"] + 0.3            # selection inflates IS
    assert abs(s["by_n"][20]["oos"]) < 0.4 and s["by_n"][20]["decay"] > 0.3
    # Undeflated, the lucky pick looks significant; deflated, it looks like noise.
    assert s["by_n"][20]["psr"] > 0.8 and s["by_n"][20]["dsr"] < s["by_n"][20]["psr"] - 0.2
    md = e4.report(s, {"variants": 40, "compiled": 40, "provider": "p", "model": "m"})
    assert "| 20 |" in md
