"""Reverse DCF and margin of safety. Deterministic code; no LLM anywhere near it.

Cash flow is free cash flow to equity (CFO - capex), so the value is compared with
market cap, not enterprise value. The base cash flow is the mean of the last
`normalize_years` trailing-twelve-month windows, one year apart, so it updates every
quarter and smooths a single good or bad year.

    value(g) = sum_{t=1..H} B(1+g)^t / (1+r)^t  +  B(1+g)^H (1+tg) / (r - tg) / (1+r)^H

    fair_value       = value(my_growth)
    margin_of_safety = 1 - market_cap / fair_value     (0.30 = price 30% below value)
    implied_growth   = g such that value(g) = market_cap  (what the price assumes)

With a non-positive base cash flow none of these is defined, and all are None.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from core.metrics import MetricSnapshot, _fcf_ttm
from core.metrics.panel import Panel, year_ago_end
from core.spec import FairValue

G_LO, G_HI = -0.5, 1.0  # bounds for implied growth; outside them we report the bound's side as None


def dcf_value(base: float, growth: float, fv: FairValue) -> float:
    r, tg, h = fv.discount_rate, fv.terminal_growth, fv.horizon_years
    pv = sum(base * (1 + growth) ** t / (1 + r) ** t for t in range(1, h + 1))
    terminal = base * (1 + growth) ** h * (1 + tg) / (r - tg)
    return pv + terminal / (1 + r) ** h


def implied_growth(base: float, market_cap: float, fv: FairValue, tol: float = 1e-7) -> float | None:
    """Growth over the horizon that the current market cap implies. value(g) rises with g."""
    if base <= 0 or market_cap <= 0:
        return None
    lo, hi = G_LO, G_HI
    if not dcf_value(base, lo, fv) <= market_cap <= dcf_value(base, hi, fv):
        return None
    while hi - lo > tol:
        mid = (lo + hi) / 2
        if dcf_value(base, mid, fv) < market_cap:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def base_cash_flow(panel: Panel, q: date, years: int) -> float | None:
    """Mean FCF over `years` TTM windows ending at q, q minus ~1 year, ..."""
    vals, end = [], q
    for i in range(years):
        if i:
            end = year_ago_end(panel.quarter_ends, end)
            if end is None:
                return None
        fcf = _fcf_ttm(panel, end)
        if fcf is None:
            return None
        vals.append(float(fcf))
    return sum(vals) / len(vals)


@dataclass(frozen=True, slots=True)
class Valuation:
    base_cash_flow: float
    fair_value: float
    market_cap: float
    margin_of_safety: float
    implied_growth: float | None
    my_growth: float


def value(snap: MetricSnapshot, fv: FairValue) -> Valuation | None:
    if snap.quarter is None or snap.market_cap is None:
        return None
    base = base_cash_flow(snap.panel, snap.quarter, fv.normalize_years)
    if base is None or base <= 0:
        return None
    fair = dcf_value(base, fv.my_growth, fv)
    return Valuation(
        base_cash_flow=base,
        fair_value=fair,
        market_cap=snap.market_cap,
        margin_of_safety=1 - snap.market_cap / fair,
        implied_growth=implied_growth(base, snap.market_cap, fv),
        my_growth=fv.my_growth,
    )


def margin_of_safety(snap: MetricSnapshot, fv: FairValue) -> float | None:
    v = value(snap, fv)
    return None if v is None else v.margin_of_safety
