"""Backtester on a two-company market with flat prices unless a test moves them.

AAA (cik 1): quarterly revenue 100 through Q1 2024, then 150 in Q2 2024 (+50% y/y) and
60 in Q3 2024 (-40%). BBB (cik 2): revenue 100 every quarter. Each 10-Q is filed 36
days after quarter end, so Q2 2024 lands 2024-08-05 (a Monday) and Q3 on 2024-11-05.
Shares: AAA 10, BBB 20, so BBB has the larger market cap. Prices 100 unless changed.
"""
from datetime import date, timedelta
from decimal import Decimal

import pytest

from core.backtest import rebalance_days, run
from core.backtest.rules import EventsUnavailable
from core.ingest.edgar import FactRow, upsert_company, upsert_facts
from core.metrics.panel import panel_concepts
from core.pit import FactHistory, Mode, snapshot
from core.prices import Bar
from core.prices.ingest import upsert_bars
from core.spec import Strategy

D = date.fromisoformat
SRC = "test"
QUARTER_ENDS = [D("2023-03-31"), D("2023-06-30"), D("2023-09-30"), D("2023-12-31"),
                D("2024-03-31"), D("2024-06-30"), D("2024-09-30")]
REVENUE = {1: [100, 100, 100, 100, 100, 150, 60], 2: [100] * 7}
SHARES = {1: 10, 2: 20}
TICKER = {1: "AAA", 2: "BBB"}


def facts(cik: int) -> list[FactRow]:
    rows = []
    for i, end in enumerate(QUARTER_ENDS):
        start = (QUARTER_ENDS[i - 1] if i else D("2022-12-31")) + timedelta(days=1)
        filed, accn = end + timedelta(days=36), f"{cik}-{i}"
        rows.append(FactRow(cik, "us-gaap", "Revenues", "USD", start, end, Decimal(REVENUE[cik][i]),
                            accn, "10-Q", None, None, filed, None))
        rows.append(FactRow(cik, "us-gaap", "CommonStockSharesOutstanding", "shares", None, end,
                            Decimal(SHARES[cik]), accn, "10-Q", None, None, filed, None))
    return rows


def weekdays(start: str, end: str):
    d, e = D(start), D(end)
    while d <= e:
        if d.weekday() < 5:
            yield d
        d += timedelta(days=1)


def bars(start="2023-01-02", end="2024-12-31", price=lambda d: 100):
    return [Bar(d, *[Decimal(price(d))] * 5, 1000) for d in weekdays(start, end)]


async def setup(conn, *, prices=None, membership=None):
    """membership: ticker -> (start, end) in the index; default both, whole period."""
    membership = membership or {"AAA": ("2015-01-01", None), "BBB": ("2015-01-01", None)}
    prices = prices or {}
    for cik, t in TICKER.items():
        await upsert_company(conn, cik, t, t)
        await upsert_facts(conn, facts(cik))
        await upsert_bars(conn, t, SRC, prices.get(t) or bars())
        start, end = membership[t]
        start, end = D(start), (D(end) if end else None)
        await conn.execute("INSERT INTO index_membership VALUES ('sp500', $1, $2, $3, 'test')", t, start, end)
        await conn.execute(
            "INSERT INTO ticker_cik (ticker, start_date, end_date, membership_start, cik, status) "
            "VALUES ($1, $2, $3, $2, $4, 'ok')", t, start, end, cik)
        await conn.execute(
            "INSERT INTO price_series (ticker, membership_start, membership_end, symbol, source, reason, status) "
            "VALUES ($1, $2, $3, $1, $4, 'test', 'ok')", t, start, end, SRC)


def spec(**kw) -> Strategy:
    base = {
        "name": "t", "description": "test",
        "universe": {"kind": "tickers", "tickers": ["AAA", "BBB"]},
        "rebalance": "daily",
        "entry": [{"metric": "revenue_growth_yoy", "op": ">", "value": 0.3}],
        "sizing": {"method": "fixed_fraction", "initial_weight": 0.1, "max_weight_per_name": 0.1,
                   "max_weight_per_cluster": 0.5, "max_adds": 0},
        "costs": {"bps_per_side": 0},
    }
    for k, v in kw.items():
        base[k] = {**base[k], **v} if isinstance(v, dict) and isinstance(base.get(k), dict) else v
    return Strategy.model_validate(base)


async def bt(conn, s, mode=Mode.PIT, start="2023-06-01", end="2024-12-31"):
    return await run(conn, s, D(start), D(end), mode=mode, source=SRC)


def buys(result, ticker=None):
    return [t for t in result.trades if t.side in ("buy", "add") and (ticker is None or t.ticker == ticker)]


# --- the core guarantee ------------------------------------------------------------

async def test_cannot_trade_on_a_filing_before_it_is_public(conn):
    await setup(conn)
    pit = await bt(conn, spec())
    naive = await bt(conn, spec(), Mode.NAIVE)
    assert [t.date for t in buys(pit)] == [D("2024-08-06")]      # day after the filing day
    assert [t.date for t in buys(naive)] == [D("2024-07-01")]    # quarter end: 36 days of lookahead


async def test_signal_uses_only_prices_before_the_trade_day(conn):
    jump = D("2024-03-04")
    await setup(conn, prices={"BBB": bars(price=lambda d: 120 if d >= jump else 100)})
    r = await bt(conn, spec(entry=[{"metric": "return_1m", "op": ">", "value": 0.1}]))
    first = buys(r)[0]
    assert (first.ticker, first.date) == ("BBB", D("2024-03-05"))
    assert first.price == pytest.approx(120)  # executed at the open of the trade day


async def test_fact_history_agrees_with_sql_snapshot(conn):
    await setup(conn)
    await upsert_facts(conn, [FactRow(1, "us-gaap", "Revenues", "USD", D("2024-01-01"), D("2024-03-31"),
                                      Decimal(999), "restate", "10-K", None, None, D("2024-08-05"), None)])
    h = await FactHistory.load(conn, 1, panel_concepts())
    for mode in Mode:
        for d in weekdays("2023-03-01", "2024-12-31"):
            if d.day not in (1, 5, 6, 15):
                continue
            sql = await snapshot(conn, 1, panel_concepts(), d, mode=mode)
            assert sorted(map(repr, h.snapshot(d, mode))) == sorted(map(repr, sql)), (mode, d)


# --- rules ---------------------------------------------------------------------------

async def test_kill_criterion_exit(conn):
    await setup(conn)
    s = spec(kill_criteria=[{"id": "collapse", "description": "x", "action": "exit",
                             "when": {"metric": "revenue_growth_yoy", "op": "<", "value": -0.2}}])
    r = await bt(conn, s)
    sells = [t for t in r.trades if t.side == "sell"]
    assert [(t.ticker, t.date, t.reason) for t in sells] == [("AAA", D("2024-11-06"), "kill:collapse")]


async def test_review_kill_blocks_adds_but_keeps_position(conn):
    await setup(conn)
    s = spec(entry=[{"metric": "revenue_growth_yoy", "op": ">", "value": -1}],
             sizing={"max_weight_per_name": 0.5, "max_adds": 5, "min_days_between_adds": 30},
             kill_criteria=[{"id": "slow", "description": "x", "action": "review",
                             "when": {"metric": "revenue_growth_yoy", "op": "<", "value": 0.01}}])
    r = await bt(conn, s, start="2024-07-01", end="2024-10-31")
    # BBB (0% growth) triggers review from day one: never bought. AAA buys after Q2 is public.
    assert {t.ticker for t in buys(r)} == {"AAA"}
    assert not any(t.side == "sell" for t in r.trades)


async def test_event_conditions_need_a_label_source(conn):
    await setup(conn)
    s = spec(kill_criteria=[{"id": "ev", "description": "x",
                             "when": {"topic": "core growth", "label": "broken"}}])
    with pytest.raises(EventsUnavailable):
        await bt(conn, s)


# --- sizing and caps -----------------------------------------------------------------

ALWAYS = [{"metric": "return_1m", "op": ">", "value": -1}]  # true whenever a month of prices exists


async def test_max_positions_ranks_by_market_cap(conn):
    await setup(conn)
    r = await bt(conn, spec(entry=ALWAYS, sizing={"max_positions": 1}))
    assert {t.ticker for t in buys(r)} == {"BBB"}  # 20 shares x 100 > 10 x 100


async def test_cluster_cap(conn):
    await setup(conn)
    r = await bt(conn, spec(entry=ALWAYS, sizing={"clusters": {"one_bet": ["AAA", "BBB"]},
                                                  "max_weight_per_cluster": 0.15}))
    w = {t.ticker: t.notional / 1_000_000 for t in buys(r)}
    assert w == pytest.approx({"BBB": 0.10, "AAA": 0.05})


async def test_adds_respect_count_and_spacing(conn):
    await setup(conn)
    s = spec(entry=ALWAYS, universe={"kind": "tickers", "tickers": ["BBB"]},
             sizing={"max_weight_per_name": 0.5, "max_weight_per_cluster": 0.5,
                     "max_adds": 2, "min_days_between_adds": 30})
    r = await bt(conn, s, start="2024-01-02", end="2024-12-31")
    sides = [(t.side, t.date) for t in buys(r)]
    assert [x[0] for x in sides] == ["buy", "add", "add"]
    gaps = [(b[1] - a[1]).days for a, b in zip(sides, sides[1:])]
    assert all(g >= 30 for g in gaps)


async def test_equal_weight(conn):
    await setup(conn)
    s = spec(entry=ALWAYS, sizing={"method": "equal_weight", "max_positions": 2,
                                   "initial_weight": 0.1, "max_weight_per_name": 0.5,
                                   "max_weight_per_cluster": 1.0, "max_gross": 1.0})
    r = await bt(conn, s, start="2024-01-02", end="2024-01-31")
    first = [t for t in r.trades if t.date == D("2024-01-02")]
    assert {t.ticker: round(t.notional / 1_000_000, 6) for t in first} == {"AAA": 0.5, "BBB": 0.5}
    assert r.equity[-1][1] == pytest.approx(1_000_000)


async def test_costs_are_charged_per_side(conn):
    await setup(conn)
    s = spec(entry=ALWAYS, costs={"bps_per_side": 10}, universe={"kind": "tickers", "tickers": ["BBB"]})
    r = await bt(conn, s, start="2024-01-02", end="2024-01-05")
    assert r.equity[0][1] == pytest.approx(1_000_000 - 100_000 * 0.001)


# --- universe and data ---------------------------------------------------------------

async def test_leaving_the_index_sells(conn):
    await setup(conn, membership={"AAA": ("2015-01-01", "2024-05-01"), "BBB": ("2015-01-01", None)})
    s = spec(entry=ALWAYS, universe={"kind": "sp500"})
    r = await bt(conn, s, start="2024-01-02", end="2024-06-30")
    sells = [(t.ticker, t.date, t.reason) for t in r.trades if t.side == "sell"]
    assert sells == [("AAA", D("2024-05-01"), "left_universe")]


async def test_current_membership_universe_is_survivorship_biased(conn):
    # AAA left in 2024-05; a "current members" universe never even considers it.
    await setup(conn, membership={"AAA": ("2015-01-01", "2024-05-01"), "BBB": ("2015-01-01", None)})
    s = spec(entry=ALWAYS, universe={"kind": "sp500", "membership": "current"})
    r = await bt(conn, s, start="2024-01-02", end="2024-06-30")
    assert {t.ticker for t in buys(r)} == {"BBB"}


async def test_dead_series_exits_at_last_price_without_losing_equity(conn):
    await setup(conn, prices={"BBB": bars(end="2024-06-28")})
    s = spec(entry=ALWAYS, universe={"kind": "tickers", "tickers": ["BBB"]})
    r = await bt(conn, s, start="2024-06-03", end="2024-07-31")
    sell = [t for t in r.trades if t.side == "sell"]
    assert [(t.reason, t.price) for t in sell] == [("no_data", 100.0)]
    assert r.notes["no_data_exits"] == 1
    assert all(v == pytest.approx(1_000_000) for _, v in r.equity)


def test_rebalance_days():
    cal = list(weekdays("2024-01-01", "2024-04-30"))
    assert rebalance_days(cal, "monthly") == [D("2024-01-01"), D("2024-02-01"), D("2024-03-01"), D("2024-04-01")]
    assert rebalance_days(cal, "quarterly") == [D("2024-01-01"), D("2024-04-01")]
    assert rebalance_days(cal, "weekly")[:2] == [D("2024-01-01"), D("2024-01-08")]
