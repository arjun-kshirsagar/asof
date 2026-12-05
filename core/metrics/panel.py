"""Quarterly panel: XBRL facts (as known at some date) -> clean quarterly series.

Pure functions, no database. Input is the output of core.pit.snapshot().

Filers report flows (revenue, cash flow) mostly as year-to-date figures: a 10-Q for
Q3 carries the 3-month and the 9-month value, and cash-flow statements often only the
9-month one. Q4 never appears on its own; it is FY minus 9M. So:

* A quarter is any duration of 80-100 days reported directly, or the difference of two
  periods that share a start date and end 80-100 days apart (H1-Q1, 9M-H1, FY-9M).
* Fallback for Q4: FY minus three contiguous quarters starting on the FY start date.
* Differences are only ever taken within one concept. Mixing tags (Revenues minus
  RevenueFromContract...) can subtract two different definitions.
* Across concepts, the priority order in core.concepts decides per quarter.
* Non-additive items (EPS) derived by subtraction are approximations; TTM EPS is the
  usual sum of four quarters.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Iterable

from core.concepts import CONCEPTS
from core.pit import ANNUAL_FORMS, Fact

Q_MIN, Q_MAX = 80, 100          # days, end - start, for one quarter (incl. 14-week quarters)
FY_MIN, FY_MAX = 350, 380       # days for a fiscal year (incl. 53-week years)
YEAR_AGO = (358, 372)           # days back to the same quarter last year
CONTIGUOUS_TOL = 3              # days of slack between one quarter's end and the next start

# item -> expected unit. Items not listed here are not part of the panel.
FLOW_ITEMS = {
    "revenue": "USD",
    "operating_income": "USD",
    "net_income": "USD",
    "cfo": "USD",
    "capex": "USD",
    "interest_expense": "USD",
    "eps_diluted": "USD/shares",
}
INSTANT_ITEMS = {
    "total_assets": "USD",
    "current_liabilities": "USD",
    "equity": "USD",
    "cash": "USD",
    "long_term_debt": "USD",
    "shares_outstanding": "shares",
}
# Duration items that are averages, not sums: only directly reported quarters are kept.
DIRECT_ONLY_ITEMS = {"diluted_shares": "shares"}
# Items whose quarter ends define "the latest quarter" of a company.
CALENDAR_ITEMS = ("revenue", "net_income", "operating_income", "cfo")


def panel_concepts() -> list[str]:
    return sorted({c for item in (*FLOW_ITEMS, *INSTANT_ITEMS, *DIRECT_ONLY_ITEMS) for c in CONCEPTS[item]})


@dataclass(frozen=True, slots=True)
class Quarter:
    start: date
    end: date
    value: Decimal
    how: str  # "3M" if reported directly, else e.g. "9M-6M", "FY-9M", "FY-Q1-Q2-Q3"
    concept: str


def _days(s: date, e: date) -> int:
    return (e - s).days


def _label(s: date, e: date) -> str:
    d = _days(s, e)
    return "FY" if FY_MIN <= d <= FY_MAX else f"{round(d / 30.44)}M"


def is_fiscal_year(f: Fact) -> bool:
    """A full fiscal year from an annual report. Some filers (Amazon) also report trailing
    twelve months in every 10-Q; those are year-long but are not fiscal years. A fiscal
    year re-filed later in an 8-K recast (Agilent) still counts: any visible version
    from an annual report qualifies."""
    annual = f.in_annual_report if f.in_annual_report is not None else f.form in ANNUAL_FORMS
    return (f.period_start is not None and annual
            and FY_MIN <= _days(f.period_start, f.period_end) <= FY_MAX)


def derive_quarters(facts: Iterable[Fact]) -> dict[date, Quarter]:
    """Quarters for ONE concept, keyed by quarter end. Direct reports win over derived ones."""
    durations = [
        f for f in facts
        if f.period_start is not None
        and (is_fiscal_year(f) or not FY_MIN <= _days(f.period_start, f.period_end) <= FY_MAX)
    ]
    out: dict[date, Quarter] = {}
    for f in durations:
        if Q_MIN <= _days(f.period_start, f.period_end) <= Q_MAX:
            out[f.period_end] = Quarter(f.period_start, f.period_end, f.value, "3M", f.concept)

    by_start: dict[date, list[Fact]] = defaultdict(list)
    for f in durations:
        by_start[f.period_start].append(f)
    for fs in by_start.values():
        fs.sort(key=lambda f: f.period_end)
        for i, b in enumerate(fs):
            if b.period_end in out:
                continue
            for a in reversed(fs[:i]):
                if Q_MIN <= _days(a.period_end, b.period_end) <= Q_MAX:
                    out[b.period_end] = Quarter(
                        a.period_end + timedelta(days=1), b.period_end, b.value - a.value,
                        f"{_label(b.period_start, b.period_end)}-{_label(a.period_start, a.period_end)}",
                        b.concept,
                    )
                    break

    # Q4 fallback: FY - (Q1 + Q2 + Q3) when no 9M figure exists.
    for fy in durations:
        if not is_fiscal_year(fy) or fy.period_end in out:
            continue
        chain = _chain_forward(out, fy.period_start, 3)
        if chain and Q_MIN <= _days(chain[-1].end, fy.period_end) <= Q_MAX:
            out[fy.period_end] = Quarter(
                chain[-1].end + timedelta(days=1), fy.period_end,
                fy.value - sum(q.value for q in chain), "FY-Q1-Q2-Q3", fy.concept,
            )
    return out


def _find_start(quarters: dict[date, Quarter], start: date) -> Quarter | None:
    for q in quarters.values():
        if abs(_days(q.start, start)) <= CONTIGUOUS_TOL:
            return q
    return None


def _chain_forward(quarters: dict[date, Quarter], start: date, n: int) -> list[Quarter] | None:
    chain: list[Quarter] = []
    cur = start
    for _ in range(n):
        q = _find_start(quarters, cur)
        if q is None:
            return None
        chain.append(q)
        cur = q.end + timedelta(days=1)
    return chain


def _previous(quarters: dict[date, Quarter], q: Quarter) -> Quarter | None:
    target = q.start - timedelta(days=1)
    for d in range(CONTIGUOUS_TOL + 1):
        for cand in (target - timedelta(days=d), target + timedelta(days=d)):
            if cand in quarters:
                return quarters[cand]
    return None


def ttm(quarters: dict[date, Quarter], end: date) -> Decimal | None:
    """Sum of the four contiguous quarters ending at `end`, spanning one fiscal year."""
    q = quarters.get(end)
    if q is None:
        return None
    total, first = q.value, q
    for _ in range(3):
        first = _previous(quarters, first)
        if first is None:
            return None
        total += first.value
    return total if FY_MIN <= _days(first.start, end) <= FY_MAX else None


def year_ago_end(ends: Iterable[date], end: date) -> date | None:
    lo, hi = YEAR_AGO
    cands = [d for d in ends if lo <= _days(d, end) <= hi]
    return min(cands, key=lambda d: abs(_days(d, end) - 365)) if cands else None


@dataclass
class Panel:
    flows: dict[str, dict[date, Quarter]] = field(default_factory=dict)
    instants: dict[str, dict[date, Decimal]] = field(default_factory=dict)
    annual: dict[str, dict[date, Decimal]] = field(default_factory=dict)  # FY values by FY end

    @property
    def quarter_ends(self) -> list[date]:
        """Newest first."""
        ends = {e for item in CALENDAR_ITEMS for e in self.flows.get(item, {})}
        return sorted(ends, reverse=True)

    def flow(self, item: str, end: date) -> Decimal | None:
        q = self.flows.get(item, {}).get(end)
        return None if q is None else q.value

    def ttm(self, item: str, end: date) -> Decimal | None:
        return ttm(self.flows.get(item, {}), end)

    def instant(self, item: str, end: date) -> Decimal | None:
        return self.instants.get(item, {}).get(end)


def build_panel(facts: Iterable[Fact]) -> Panel:
    by_concept_unit: dict[tuple[str, str | None], list[Fact]] = defaultdict(list)
    for f in facts:
        by_concept_unit[(f.concept, f.unit)].append(f)

    p = Panel()
    for item, unit in FLOW_ITEMS.items():
        merged: dict[date, Quarter] = {}
        annual: dict[date, Decimal] = {}
        for concept in CONCEPTS[item]:  # priority order: first concept to cover a period wins
            fs = by_concept_unit.get((concept, unit), [])
            for end, q in derive_quarters(fs).items():
                merged.setdefault(end, q)
            for f in fs:
                if is_fiscal_year(f):
                    annual.setdefault(f.period_end, f.value)
        p.flows[item], p.annual[item] = merged, annual

    for item, unit in DIRECT_ONLY_ITEMS.items():
        direct: dict[date, Quarter] = {}
        for concept in CONCEPTS[item]:
            for f in by_concept_unit.get((concept, unit), []):
                if f.period_start and Q_MIN <= _days(f.period_start, f.period_end) <= Q_MAX:
                    direct.setdefault(f.period_end, Quarter(f.period_start, f.period_end, f.value, "3M", concept))
        p.flows[item] = direct

    for item, unit in INSTANT_ITEMS.items():
        merged_i: dict[date, Decimal] = {}
        for concept in CONCEPTS[item]:
            for f in by_concept_unit.get((concept, unit), []):
                if f.period_start is None:
                    merged_i.setdefault(f.period_end, f.value)
        p.instants[item] = merged_i
    return p
