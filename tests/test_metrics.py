"""Metrics on a hand-built company, through the database, in both modes.

Company 42, calendar fiscal year. Quarterly revenue 100/110/120/130 in 2023 and
120/130/140/150 in 2024, each 10-Q filed ~30 days after quarter end; the 10-K
(FY 2024, giving Q4 by FY-9M) filed 2025-02-15. Q1 2024 revenue is restated from
120 to 125 in a filing dated 2025-04-30.
"""
from datetime import date, timedelta
from decimal import Decimal

import pytest

from core.ingest.edgar import FactRow, upsert_company, upsert_facts
from core.metrics import COMPUTED, FUNDAMENTAL, NOT_HERE, PriceBar, evaluate, market_cap
from core.pit import Mode
from core.prices import Bar
from core.prices.ingest import upsert_bars
from core.spec import FUNDAMENTAL_METRICS, PRICE_METRICS

D = date.fromisoformat
CIK, SYM, SRC = 42, "XYZ", "test"
QUARTERS = [("2023-01-01", "2023-03-31"), ("2023-04-01", "2023-06-30"), ("2023-07-01", "2023-09-30"),
            ("2023-10-01", "2023-12-31"), ("2024-01-01", "2024-03-31"), ("2024-04-01", "2024-06-30"),
            ("2024-07-01", "2024-09-30"), ("2024-10-01", "2024-12-31")]
REVENUE = [100, 110, 120, 130, 120, 130, 140, 150]


def row(concept, start, end, value, filed, accn, unit="USD", form="10-Q"):
    return FactRow(CIK, "us-gaap", concept, unit, D(start) if start else None, D(end), Decimal(value),
                   accn, form, None, None, D(filed), None)


def build_rows():
    rows = []
    for i, ((s, e), rev) in enumerate(zip(QUARTERS, REVENUE)):
        filed = str(D(e) + timedelta(days=30)) if i != 7 else "2025-02-15"
        accn = f"q{i}"
        if i == 7:  # Q4 2024 only via the 10-K: FY and 9M
            rows += [row("Revenues", "2024-01-01", "2024-12-31", sum(REVENUE[4:]), filed, accn, form="10-K"),
                     row("Revenues", "2024-01-01", "2024-09-30", sum(REVENUE[4:7]), filed, accn, form="10-K")]
        else:
            rows.append(row("Revenues", s, e, rev, filed, accn))
        rows += [
            row("OperatingIncomeLoss", s, e, rev // 5, filed, accn),
            row("NetIncomeLoss", s, e, rev // 10, filed, accn),
            row("NetCashProvidedByUsedInOperatingActivities", s, e, rev // 4, filed, accn),
            row("PaymentsToAcquirePropertyPlantAndEquipment", s, e, rev // 20, filed, accn),
            row("Assets", None, e, 1000, filed, accn),
            row("LiabilitiesCurrent", None, e, 200, filed, accn),
            row("StockholdersEquity", None, e, 500, filed, accn),
            row("LongTermDebt", None, e, 100, filed, accn),
            row("CashAndCashEquivalentsAtCarryingValue", None, e, 50, filed, accn),
            row("CommonStockSharesOutstanding", None, e, 10, filed, accn, unit="shares"),
        ]
    rows.append(row("Revenues", "2024-01-01", "2024-03-31", 125, "2025-04-30", "restate"))
    return rows


def bars(start: str, n: int, close=Decimal(100), split_on: date | None = None):
    """n weekday bars; a 2:1 split halves the close from split_on (adj_close stays flat)."""
    out, d = [], D(start)
    while len(out) < n:
        if d.weekday() < 5:
            c = close / 2 if split_on and d >= split_on else close
            out.append(Bar(d, c, c, c, c, Decimal(50), 1000))
        d += timedelta(days=1)
    return out


@pytest.fixture
async def db(conn):
    await upsert_company(conn, CIK, SYM, "Example")
    await upsert_facts(conn, build_rows())
    await upsert_bars(conn, SYM, SRC, bars("2023-06-01", 600))
    return conn


async def ev(db, as_of, mode=Mode.PIT):
    return await evaluate(db, CIK, SYM, D(as_of), mode=mode, source=SRC)


def test_every_spec_metric_is_computed_or_owned_elsewhere():
    assert COMPUTED | NOT_HERE == set(FUNDAMENTAL_METRICS) | set(PRICE_METRICS)
    assert NOT_HERE == {"margin_of_safety"}


async def test_fundamentals_at_latest_visible_quarter(db):
    s = await ev(db, "2025-03-01")  # 10-K for 2024 filed 2025-02-15 is visible
    assert s.quarter == D("2024-12-31")
    assert s.value("revenue_growth_yoy") == pytest.approx(150 / 130 - 1)        # Q4 derived FY-9M
    assert s.value("operating_margin") == pytest.approx(sum(r // 5 for r in REVENUE[4:]) / 540)
    fcf = sum(r // 4 - r // 20 for r in REVENUE[4:])
    assert s.value("fcf_margin") == pytest.approx(fcf / 540)
    assert s.value("capex_to_cfo") == pytest.approx(sum(r // 20 for r in REVENUE[4:]) / sum(r // 4 for r in REVENUE[4:]))
    assert s.value("roce") == pytest.approx(sum(r // 5 for r in REVENUE[4:]) / 800)
    assert s.value("debt_to_equity") == pytest.approx(0.2)
    assert s.value("share_count_change_yoy") == pytest.approx(0.0)
    assert s.value("interest_coverage") is None  # no interest tag: unknown, not infinite


async def test_cannot_see_a_quarter_before_it_is_filed(db):
    before = await ev(db, "2025-02-15")  # filing day itself: not visible
    after = await ev(db, "2025-02-16")
    assert before.quarter == D("2024-09-30")
    assert after.quarter == D("2024-12-31")


async def test_naive_mode_sees_unfiled_quarter_and_restatement(db):
    pit = await ev(db, "2025-01-10")
    naive = await ev(db, "2025-01-10", Mode.NAIVE)
    assert pit.quarter == D("2024-09-30")
    assert naive.quarter == D("2024-12-31")  # 10-K not filed until 2025-02-15
    # Q1 2024 growth: PIT uses 120 as filed; NAIVE uses the 2025 restatement (125).
    assert pit.history("revenue_growth_yoy", 3)[-1] == pytest.approx(120 / 100 - 1)
    assert naive.history("revenue_growth_yoy", 4)[-1] == pytest.approx(125 / 100 - 1)


async def test_history_for_consecutive_quarter_conditions(db):
    s = await ev(db, "2025-03-01")
    g = s.history("revenue_growth_yoy", 3)
    assert g == pytest.approx([150 / 130 - 1, 140 / 120 - 1, 130 / 110 - 1])
    assert s.history("revenue_growth_yoy", 10)[-1] is None  # padded beyond available data


async def test_stale_fundamentals_are_missing(db):
    s = await ev(db, "2026-01-01")  # > STALE_DAYS after the last quarter
    assert s.quarter is None
    assert all(s.value(m) is None for m in FUNDAMENTAL)


async def test_price_metrics_use_only_bars_before_as_of(db):
    await upsert_bars(db, SYM, SRC, [Bar(D("2025-03-03"), *[Decimal(1)] * 5, 1)])  # crash on as_of day
    s = await ev(db, "2025-03-03")
    assert s.value("return_1m") == pytest.approx(0.0)
    assert s.value("drawdown_52w") == pytest.approx(0.0)
    mcap = 10 * 100
    assert s.value("pe_ttm") == pytest.approx(mcap / sum(r // 10 for r in REVENUE[4:]))
    assert s.value("pb") == pytest.approx(mcap / 500)
    assert s.value("fcf_yield") == pytest.approx(sum(r // 4 - r // 20 for r in REVENUE[4:]) / mcap)
    assert s.value("ev_ebit") == pytest.approx((mcap + 100 - 50) / sum(r // 5 for r in REVENUE[4:]))


async def test_pe_normalized_needs_three_fiscal_years(db):
    s = await ev(db, "2025-03-01")
    assert s.value("pe_normalized") is None  # only FY2024 is reported as a full year


def test_market_cap_survives_a_split_between_filings():
    # 10 shares at 100 on the share-count date; a 2:1 split later halves the close, but the
    # adjusted close is flat. Market cap must stay 1000, not drop to 500.
    at_shares = PriceBar(D("2024-12-31"), Decimal(100), Decimal(50))
    after_split = PriceBar(D("2025-02-28"), Decimal(50), Decimal(50))
    assert market_cap(Decimal(10), at_shares, after_split) == Decimal(1000)


async def test_losses_give_none_not_negative_pe(db):
    await upsert_facts(db, [row("NetIncomeLoss", s, e, -50, "2025-02-20", f"loss{i}")
                            for i, (s, e) in enumerate(QUARTERS) if i >= 4])
    s = await ev(db, "2025-03-01")
    assert s.value("pe_ttm") is None


async def test_market_cap_falls_back_to_diluted_shares(db):
    await db.execute("DELETE FROM facts WHERE concept = 'CommonStockSharesOutstanding'")
    await upsert_facts(db, [row("WeightedAverageNumberOfDilutedSharesOutstanding", "2024-10-01", "2024-12-31",
                                20, "2025-02-15", "q7", unit="shares")])
    s = await ev(db, "2025-03-01")
    assert s.value("pb") == pytest.approx(20 * 100 / 500)


async def test_fiscal_year_recast_in_8k_still_counts(db):
    # Agilent-style: the FY figure is re-filed later in an 8-K; it is still a fiscal year.
    await upsert_facts(db, [row("Revenues", "2024-01-01", "2024-12-31", 540, "2025-02-20", "recast", form="8-K")])
    s = await ev(db, "2025-03-01")
    assert s.panel.flows["revenue"][D("2024-12-31")].how == "FY-9M"


async def test_annual_flag_is_point_in_time(db):
    # A year-long period seen only in a 10-Q so far is not a fiscal year, even if a later
    # 10-K (not yet visible) will report it.
    await upsert_facts(db, [
        row("Revenues", "2024-04-01", "2025-03-31", 999, "2025-04-30", "ttm", form="10-Q"),
        row("Revenues", "2024-04-01", "2025-03-31", 999, "2026-02-01", "later", form="10-K"),
    ])
    pit = await ev(db, "2025-05-15")
    naive = await ev(db, "2025-05-15", Mode.NAIVE)
    assert D("2025-03-31") not in pit.panel.annual["revenue"]
    assert D("2025-03-31") in naive.panel.annual["revenue"]
