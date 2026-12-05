"""Reverse DCF against a hand-computed case.

Base 100, growth 10%, discount 10%, 3 years, terminal growth 2%:
  each year's discounted cash flow is exactly 100   -> 300
  terminal: 100 * 1.1^3 * 1.02 / 0.08 / 1.1^3 = 1275
  value = 1575
"""
from datetime import date
from decimal import Decimal

import pytest

from core.metrics import MetricSnapshot
from core.metrics.panel import Panel, Quarter
from core.pit import Mode
from core.spec import FairValue
from core.valuation import base_cash_flow, dcf_value, implied_growth, margin_of_safety, value

FV = FairValue(discount_rate=0.10, my_growth=0.10, horizon_years=3, terminal_growth=0.02, normalize_years=1)


def test_hand_computed_value():
    assert dcf_value(100, 0.10, FV) == pytest.approx(1575)


def test_value_rises_with_growth_and_implied_growth_inverts_it():
    assert dcf_value(100, 0.05, FV) < dcf_value(100, 0.10, FV) < dcf_value(100, 0.15, FV)
    assert implied_growth(100, 1575, FV) == pytest.approx(0.10, abs=1e-6)
    for g in (-0.2, 0.0, 0.07, 0.4):
        assert implied_growth(100, dcf_value(100, g, FV), FV) == pytest.approx(g, abs=1e-6)


def test_implied_growth_undefined_cases():
    assert implied_growth(-5, 1000, FV) is None            # negative cash flow
    assert implied_growth(100, 10**12, FV) is None          # needs growth beyond 100%/yr


def panel(fcf_by_quarter: list[int]) -> Panel:
    """Quarters of 2023-2024; CFO = fcf + 10, capex = 10."""
    ends = [date(2023, 3, 31), date(2023, 6, 30), date(2023, 9, 30), date(2023, 12, 31),
            date(2024, 3, 31), date(2024, 6, 30), date(2024, 9, 30), date(2024, 12, 31)]
    starts = [date(2023, 1, 1), date(2023, 4, 1), date(2023, 7, 1), date(2023, 10, 1),
              date(2024, 1, 1), date(2024, 4, 1), date(2024, 7, 1), date(2024, 10, 1)]
    q = lambda v, s, e: Quarter(s, e, Decimal(v), "3M", "x")
    return Panel(flows={
        "cfo": {e: q(f + 10, s, e) for s, e, f in zip(starts, ends, fcf_by_quarter)},
        "capex": {e: q(10, s, e) for s, e in zip(starts, ends)},
        "revenue": {e: q(1, s, e) for s, e in zip(starts, ends)},
    })


def test_base_cash_flow_normalizes_over_ttm_windows():
    p = panel([10] * 4 + [20] * 4)     # FCF TTM 40 in 2023, 80 in 2024
    assert base_cash_flow(p, date(2024, 12, 31), 1) == 80
    assert base_cash_flow(p, date(2024, 12, 31), 2) == 60
    assert base_cash_flow(p, date(2024, 12, 31), 3) is None   # not enough history


def snap(p: Panel, mcap: float | None) -> MetricSnapshot:
    return MetricSnapshot(date(2025, 3, 1), Mode.PIT, date(2024, 12, 31), {}, p, mcap)


def test_margin_of_safety():
    p = panel([25] * 8)                 # FCF TTM 100
    assert margin_of_safety(snap(p, 1575 * 0.7), FV) == pytest.approx(0.30)
    assert margin_of_safety(snap(p, 1575 * 1.5), FV) == pytest.approx(-0.50)
    v = value(snap(p, 1575.0), FV)
    assert v.implied_growth == pytest.approx(0.10, abs=1e-6) and v.fair_value == pytest.approx(1575)


def test_no_margin_of_safety_without_market_cap_or_positive_cash_flow():
    assert margin_of_safety(snap(panel([25] * 8), None), FV) is None
    assert margin_of_safety(snap(panel([-30] * 8), 1000.0), FV) is None
