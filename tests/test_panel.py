"""Quarter derivation on hand-built facts. Fiscal year = calendar year unless noted."""
from datetime import date
from decimal import Decimal

from core.metrics.panel import build_panel, derive_quarters, ttm, year_ago_end
from core.pit import Fact

D = date.fromisoformat
REV = "Revenues"


def F(concept, start, end, value, filed="2030-01-01", unit="USD", form=None):
    s, e = D(start) if start else None, D(end)
    form = form or ("10-K" if s and (e - s).days > 300 else "10-Q")
    return Fact(concept, s, e, Decimal(value), D(filed), "a", form, unit)


def vals(quarters):
    return {str(e): (int(q.value), q.how) for e, q in sorted(quarters.items())}


def test_direct_quarters_win_and_ytd_differences_fill_gaps():
    # Cash-flow style: only YTD figures, plus one directly reported quarter.
    facts = [
        F(REV, "2023-01-01", "2023-03-31", 100),
        F(REV, "2023-01-01", "2023-06-30", 230),   # H1
        F(REV, "2023-04-01", "2023-06-30", 125),   # direct Q2 disagrees with H1-Q1 (=130): direct wins
        F(REV, "2023-01-01", "2023-09-30", 390),   # 9M
        F(REV, "2023-01-01", "2023-12-31", 560),   # FY
    ]
    assert vals(derive_quarters(facts)) == {
        "2023-03-31": (100, "3M"),
        "2023-06-30": (125, "3M"),
        "2023-09-30": (160, "9M-6M"),
        "2023-12-31": (170, "FY-9M"),
    }


def test_q4_fallback_from_three_quarters_when_no_9m():
    facts = [
        F(REV, "2023-01-01", "2023-03-31", 100),
        F(REV, "2023-04-01", "2023-06-30", 110),
        F(REV, "2023-07-01", "2023-09-30", 120),
        F(REV, "2023-01-01", "2023-12-31", 460),
    ]
    q = derive_quarters(facts)
    assert (int(q[D("2023-12-31")].value), q[D("2023-12-31")].how) == (130, "FY-Q1-Q2-Q3")


def test_q4_fallback_needs_contiguous_quarters():
    facts = [
        F(REV, "2023-01-01", "2023-03-31", 100),
        F(REV, "2023-07-01", "2023-09-30", 120),   # Q2 missing
        F(REV, "2023-01-01", "2023-12-31", 460),
    ]
    assert D("2023-12-31") not in derive_quarters(facts)


def test_52_53_week_fiscal_year():
    # Apple-style: FY ends last Saturday of September; Q1 is 14 weeks.
    facts = [
        F(REV, "2022-09-25", "2022-12-31", 117),   # 97 days
        F(REV, "2022-09-25", "2023-04-01", 212),   # H1
        F(REV, "2022-09-25", "2023-07-01", 294),   # 9M
        F(REV, "2022-09-25", "2023-09-30", 383),   # FY, 370 days
    ]
    q = derive_quarters(facts)
    assert [int(q[e].value) for e in sorted(q)] == [117, 95, 82, 89]
    assert ttm(q, D("2023-09-30")) == Decimal(383)


def test_ttm_requires_four_contiguous_quarters():
    q = derive_quarters([
        F(REV, "2023-01-01", "2023-03-31", 1),
        F(REV, "2023-04-01", "2023-06-30", 2),
        F(REV, "2023-07-01", "2023-09-30", 3),
        F(REV, "2023-10-01", "2023-12-31", 4),
        F(REV, "2024-04-01", "2024-06-30", 6),     # Q1 2024 missing
    ])
    assert ttm(q, D("2023-12-31")) == 10
    assert ttm(q, D("2024-06-30")) is None


def test_year_ago_end():
    ends = [D("2023-06-30"), D("2023-09-30"), D("2024-03-31")]
    assert year_ago_end(ends, D("2024-06-30")) == D("2023-06-30")
    assert year_ago_end(ends, D("2024-12-31")) is None


def test_panel_never_subtracts_across_concepts():
    new = "RevenueFromContractWithCustomerExcludingAssessedTax"
    facts = [
        F(REV, "2018-01-01", "2018-03-31", 100),   # old tag, Q1 only
        F(new, "2018-01-01", "2018-06-30", 999),   # new tag, H1 only: H1(new) - Q1(old) is NOT a quarter
        F(new, "2018-04-01", "2018-06-30", 210),
    ]
    p = build_panel(facts)
    assert p.flow("revenue", D("2018-06-30")) == 210
    assert p.flows["revenue"][D("2018-06-30")].how == "3M"


def test_panel_concept_priority_and_units():
    new = "RevenueFromContractWithCustomerExcludingAssessedTax"
    facts = [
        F(REV, "2019-01-01", "2019-03-31", 90),
        F(new, "2019-01-01", "2019-03-31", 100),    # preferred concept
        F("EarningsPerShareDiluted", "2019-01-01", "2019-03-31", "1.5", unit="USD/shares"),
        F("Assets", None, "2019-03-31", 5000),
        F("CommonStockSharesOutstanding", None, "2019-03-31", 10, unit="shares"),
        F("Assets", None, "2019-03-31", 7, unit="EUR"),  # wrong unit ignored
    ]
    p = build_panel(facts)
    assert p.flow("revenue", D("2019-03-31")) == 100
    assert p.flow("eps_diluted", D("2019-03-31")) == Decimal("1.5")
    assert p.instant("total_assets", D("2019-03-31")) == 5000
    assert p.instant("shares_outstanding", D("2019-03-31")) == 10
    assert p.quarter_ends == [D("2019-03-31")]


def test_weighted_shares_kept_only_when_reported_directly():
    facts = [
        F("WeightedAverageNumberOfDilutedSharesOutstanding", "2023-01-01", "2023-03-31", 100, unit="shares"),
        F("WeightedAverageNumberOfDilutedSharesOutstanding", "2023-01-01", "2023-06-30", 99, unit="shares"),
    ]
    p = build_panel(facts)
    assert list(p.flows["diluted_shares"]) == [D("2023-03-31")]  # H1 average minus Q1 is meaningless


def test_trailing_twelve_months_in_10q_are_not_fiscal_years():
    # Amazon-style: every 10-Q also reports the trailing twelve months.
    facts = [
        F(REV, "2023-01-01", "2023-12-31", 400),                        # FY from the 10-K
        F(REV, "2023-04-01", "2024-03-31", 440, form="10-Q"),           # TTM in Q1 10-Q
        F(REV, "2024-01-01", "2024-03-31", 120),
        F(REV, "2023-07-01", "2023-09-30", 105),
        F(REV, "2023-10-01", "2023-12-31", 110),
        F(REV, "2023-01-01", "2023-03-31", 80),
    ]
    p = build_panel(facts)
    assert list(p.annual["revenue"]) == [D("2023-12-31")]
    assert D("2024-03-31") in p.flows["revenue"] and p.flows["revenue"][D("2024-03-31")].how == "3M"
    # No 6M figure starting 2023-04-01 exists, and the TTM must not be used as one.
    assert D("2023-06-30") not in p.flows["revenue"]
