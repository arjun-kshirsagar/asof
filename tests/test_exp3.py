"""Experiment 3: masking and the statistics, no database or LLM."""
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "research"))
import exp3_hindsight as e3  # noqa: E402


def test_name_variants():
    assert e3.name_variants("JPMORGAN CHASE & CO")[:2] == ["JPMORGAN CHASE & CO", "JPMORGAN CHASE"]
    assert "Alphabet" in e3.name_variants("Alphabet Inc.")
    assert "General" not in e3.name_variants("General Electric Company")
    assert "General Electric" in e3.name_variants("General Electric Company")
    assert {"ENTERGY CORP", "ENTERGY"} <= set(e3.name_variants("ENTERGY CORP /DE/"))
    assert {"WELLS FARGO & COMPANY", "WELLS FARGO"} <= set(e3.name_variants("WELLS FARGO & COMPANY/MN"))


def test_mask_removes_identity_and_dates():
    text = ("Alphabet Inc. (NASDAQ: GOOGL) announced on January 30, 2024 that Alphabet's Q4'23 revenue "
            "rose; fiscal 2023 was strong. FY24 guidance. Filed 1/30/2024 and 2024-01-30. Item C applies.")
    m = e3.mask(text, e3.name_variants("Alphabet Inc."), ["GOOGL", "C"])
    for leak in ("Alphabet", "GOOGL", "2024", "2023", "'23", "FY24", "January 30"):
        assert leak not in m, leak
    assert "the Company" in m and "NASDAQ: [TICKER]" in m and "[DATE]" in m
    assert "Item C applies" in m   # one-letter ticker only masked when exchange-qualified


def test_spearman_and_spread():
    assert e3.spearman([1, 2, 3, 4], [10, 20, 30, 40]) == 1.0
    assert e3.spearman([1, 1, 1], [1, 2, 3]) != e3.spearman([1, 1, 1], [1, 2, 3])   # nan: no variation
    assert abs(e3.spread([1, 1, 0, -1], [0.1, 0.3, 0.0, -0.2]) - 0.3) < 1e-12


def test_analyze_detects_hindsight_in_synthetic_data():
    rng = np.random.default_rng(3)
    rows = []
    for k in range(240):
        y = rng.normal(0, 0.08)
        hind = "intact" if y > 0.02 else ("broken" if y < -0.02 else "at_risk")   # knows the future
        blind = rng.choice(["intact", "at_risk", "broken"])
        rows.append({"accn": str(k), "month": f"{2016 + k % 9}-{1 + k % 12:02d}", "outcome": y,
                     "unmasked": hind, "masked": blind})
    rows.append({"accn": "x", "month": "2016-01", "outcome": None, "unmasked": "intact", "masked": "intact"})
    res = e3.analyze(rows, n_boot=300)
    assert res["unmasked"]["ic"] > 0.7 and abs(res["masked"]["ic"]) < 0.2
    assert res["paired"]["ic_diff_ci"][0] > 0 and res["paired"]["n"] == 240
    assert "Primary" in e3.report(res, {"provider": "p", "model": "m"})


def test_sample_reads_back(tmp_path, monkeypatch):
    from datetime import date, datetime, timezone
    monkeypatch.setattr(e3, "SAMPLE", tmp_path / "s.csv")
    monkeypatch.setattr(e3, "OUT", tmp_path)
    it = e3.Item("a-1", 1, "AAA", "AAA", "Aaa Inc", date(2020, 1, 2), datetime(2020, 1, 2, 21, tzinfo=timezone.utc))
    e3.write_sample([it])
    assert e3.read_sample() == [it]
