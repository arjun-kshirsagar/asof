"""Metrics as of a date, in PIT or NAIVE mode.

    snap = await evaluate(conn, cik, symbol, as_of, mode=Mode.PIT)
    snap.value("fcf_margin")                 # at the latest quarter visible at as_of
    snap.history("revenue_growth_yoy", n=2)  # last n quarters, newest first (for for_quarters)

Definitions (q = latest quarter visible at as_of; TTM = four contiguous quarters):

  revenue_growth_yoy   revenue(q) / revenue(same quarter last year) - 1
  eps_growth_yoy       TTM diluted EPS vs TTM a year earlier
  fcf_growth_yoy       TTM FCF vs TTM a year earlier            (FCF = CFO - capex)
  operating_margin     TTM operating income / TTM revenue
  fcf_margin           TTM FCF / TTM revenue
  roce                 TTM operating income / (total assets - current liabilities) at q
  roe                  TTM net income / equity at q
  capex_to_cfo         TTM capex / TTM CFO
  debt_to_equity       long-term debt / equity at q
  interest_coverage    TTM operating income / TTM interest expense (inf if interest is 0)
  share_count_change_yoy  shares outstanding now vs about a year earlier (diluted
                       weighted-average shares if the filer tags no total count)

  pe_ttm               market cap / TTM net income
  pe_normalized        market cap / mean net income of the last 3 fiscal years
  ev_ebit              (market cap + long-term debt - cash) / TTM operating income
  fcf_yield            TTM FCF / market cap
  pb                   market cap / equity
  return_1m            total return over the last 21 trading days
  drawdown_52w         last adjusted close / max over 252 trading days - 1
  margin_of_safety     T11 (reverse DCF), not computed here

Conventions:
* A ratio whose denominator is <= 0 where that makes it meaningless (P/E on a loss,
  growth from a negative base, ROE on negative equity) is None, never a sign-flipped
  number. A condition on a None metric is false.
* Fundamentals older than STALE_DAYS at as_of are treated as missing.
* Prices: only bars strictly before as_of (decisions are made before the session).
* Market cap = shares (latest filed) x close on the share-count date x total return
  since then. This survives splits between filings; dividends since the share-count
  date inflate it slightly (by the yield over at most a quarter or two).
* Known gap: companies with share classes priced very differently (BRK.A/BRK.B) get a
  wrong market cap from a single price series.
"""
from __future__ import annotations

import math
import os
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Callable

import asyncpg

from core.metrics.panel import Panel, build_panel, panel_concepts, year_ago_end
from core.pit import Mode, snapshot
from core.spec import FUNDAMENTAL_METRICS, PRICE_METRICS

STALE_DAYS = 200
PRICE_STALE_DAYS = 10
NOT_HERE = {"margin_of_safety"}  # computed by core.valuation (T11)


def _f(x: Decimal | float | None) -> float | None:
    return None if x is None else float(x)


def _ratio(a, b, *, positive_denominator: bool = True) -> float | None:
    if a is None or b is None:
        return None
    if b == 0 or (positive_denominator and b < 0):
        return None
    return float(a) / float(b)


def _growth(now, before) -> float | None:
    r = _ratio(now, before)
    return None if r is None else r - 1


def _fcf_ttm(p: Panel, q: date) -> Decimal | None:
    cfo, capex = p.ttm("cfo", q), p.ttm("capex", q)
    return None if cfo is None or capex is None else cfo - capex


def _share_series(p: Panel) -> dict[date, Decimal]:
    """Shares outstanding by date; diluted weighted-average shares by quarter end where a
    filer tags no total share count (per-class only, e.g. Meta)."""
    series = p.instants.get("shares_outstanding", {})
    if series:
        return series
    return {e: q.value for e, q in p.flows.get("diluted_shares", {}).items()}


def _shares_at(p: Panel, q: date) -> tuple[date, Decimal] | None:
    """Latest share count on or before q (+ ~a quarter, for cover-page dates), if not stale."""
    series = _share_series(p)
    cands = [d for d in series if q - timedelta(days=200) <= d <= q + timedelta(days=100)]
    if not cands:
        return None
    d = max(cands)
    return d, series[d]


# --- fundamental metrics: f(panel, q) ---------------------------------------------

def _revenue_growth(p: Panel, q: date):
    ya = year_ago_end(p.flows.get("revenue", {}), q)
    return None if ya is None else _growth(p.flow("revenue", q), p.flow("revenue", ya))


def _ttm_growth(item_fn: Callable[[Panel, date], Decimal | None]):
    def fn(p: Panel, q: date):
        ya = year_ago_end(p.quarter_ends, q)
        return None if ya is None else _growth(item_fn(p, q), item_fn(p, ya))
    return fn


def _share_change(p: Panel, q: date):
    now = _shares_at(p, q)
    if now is None:
        return None
    series = _share_series(p)
    prev = [d for d in series if 330 <= (now[0] - d).days <= 400]
    if not prev:
        return None
    d = min(prev, key=lambda d: abs((now[0] - d).days - 365))
    return _growth(now[1], series[d])


def _interest_coverage(p: Panel, q: date):
    ebit, interest = p.ttm("operating_income", q), p.ttm("interest_expense", q)
    if ebit is None or interest is None:
        return None
    return math.inf if interest == 0 else _ratio(ebit, interest)


def _roce(p: Panel, q: date):
    assets, cl = p.instant("total_assets", q), p.instant("current_liabilities", q)
    return None if assets is None or cl is None else _ratio(p.ttm("operating_income", q), assets - cl)


FUNDAMENTAL: dict[str, Callable[[Panel, date], float | None]] = {
    "revenue_growth_yoy": _revenue_growth,
    "eps_growth_yoy": _ttm_growth(lambda p, q: p.ttm("eps_diluted", q)),
    "fcf_growth_yoy": _ttm_growth(_fcf_ttm),
    "operating_margin": lambda p, q: _ratio(p.ttm("operating_income", q), p.ttm("revenue", q)),
    "fcf_margin": lambda p, q: _ratio(_fcf_ttm(p, q), p.ttm("revenue", q)),
    "roce": _roce,
    "roe": lambda p, q: _ratio(p.ttm("net_income", q), p.instant("equity", q)),
    "capex_to_cfo": lambda p, q: _ratio(p.ttm("capex", q), p.ttm("cfo", q)),
    "debt_to_equity": lambda p, q: _ratio(p.instant("long_term_debt", q), p.instant("equity", q)),
    "interest_coverage": _interest_coverage,
    "share_count_change_yoy": _share_change,
}


# --- prices -------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class PriceBar:
    date: date
    close: Decimal
    adj_close: Decimal


async def bars_before(conn: asyncpg.Connection, symbol: str, as_of: date, n: int, source: str) -> list[PriceBar]:
    """The last n bars strictly before as_of, oldest first."""
    rows = await conn.fetch(
        """SELECT date, close, adj_close FROM prices
           WHERE ticker = $1 AND source = $2 AND date < $3
           ORDER BY date DESC LIMIT $4""",
        symbol, source, as_of, n,
    )
    return [PriceBar(**dict(r)) for r in reversed(rows)]


async def bar_on_or_before(conn: asyncpg.Connection, symbol: str, d: date, source: str) -> PriceBar | None:
    r = await conn.fetchrow(
        """SELECT date, close, adj_close FROM prices
           WHERE ticker = $1 AND source = $2 AND date <= $3
           ORDER BY date DESC LIMIT 1""",
        symbol, source, d,
    )
    return None if r is None else PriceBar(**dict(r))


def market_cap(shares: Decimal, at_share_date: PriceBar, last: PriceBar) -> Decimal:
    return shares * at_share_date.close * (last.adj_close / at_share_date.adj_close)


# --- snapshot ----------------------------------------------------------------------

@dataclass
class MetricSnapshot:
    as_of: date
    mode: Mode
    quarter: date | None              # latest quarter used for fundamentals
    values: dict[str, float | None]
    panel: Panel
    market_cap: float | None = None

    def value(self, metric: str) -> float | None:
        return self.values.get(metric)

    def history(self, metric: str, n: int) -> list[float | None]:
        """Fundamental metric at the last n quarters visible at as_of, newest first."""
        fn = FUNDAMENTAL[metric]
        ends = self.panel.quarter_ends[:n] if self.quarter else []
        return [fn(self.panel, q) for q in ends] + [None] * (n - len(ends))


def fundamentals(panel: Panel, as_of: date) -> tuple[date | None, dict[str, float | None]]:
    ends = panel.quarter_ends
    q = ends[0] if ends and (as_of - ends[0]).days <= STALE_DAYS else None
    return q, {m: (None if q is None else fn(panel, q)) for m, fn in FUNDAMENTAL.items()}


def price_metrics(panel: Panel, q: date | None, bars: list[PriceBar], share_bar: PriceBar | None,
                  shares: Decimal | None, as_of: date) -> tuple[dict[str, float | None], Decimal | None]:
    out: dict[str, float | None] = {m: None for m in PRICE_METRICS if m not in NOT_HERE}
    if not bars or (as_of - bars[-1].date).days > PRICE_STALE_DAYS:
        return out, None
    last = bars[-1]
    if len(bars) > 21:
        out["return_1m"] = float(last.adj_close / bars[-22].adj_close) - 1
    if len(bars) >= 252:
        out["drawdown_52w"] = float(last.adj_close / max(b.adj_close for b in bars[-252:])) - 1
    if q is None or shares is None or share_bar is None:
        return out, None
    mcap = market_cap(shares, share_bar, last)
    ni_ttm = panel.ttm("net_income", q)
    out["pe_ttm"] = _ratio(mcap, ni_ttm)
    fy = sorted((d for d in panel.annual.get("net_income", {}) if d <= q), reverse=True)[:3]
    if len(fy) == 3 and 700 <= (fy[0] - fy[2]).days <= 760:
        out["pe_normalized"] = _ratio(mcap, sum(panel.annual["net_income"][d] for d in fy) / 3)
    debt, cash = panel.instant("long_term_debt", q), panel.instant("cash", q)
    if debt is not None and cash is not None:
        out["ev_ebit"] = _ratio(mcap + debt - cash, panel.ttm("operating_income", q))
    out["fcf_yield"] = _ratio(_fcf_ttm(panel, q), mcap)
    out["pb"] = _ratio(mcap, panel.instant("equity", q))
    return out, mcap


def compute(
    panel: Panel,
    as_of: date,
    mode: Mode,
    bars: list[PriceBar],
    share_bar_on_or_before: Callable[[date], PriceBar | None],
) -> MetricSnapshot:
    """Pure: metrics from a panel and the price bars strictly before as_of (oldest first,
    at least 252 of them if available). Shared by evaluate() and the backtester."""
    assert not bars or bars[-1].date < as_of, "bars must end before as_of"
    q, values = fundamentals(panel, as_of)
    share_bar = shares = None
    sh = _shares_at(panel, q) if q else None
    if sh and bars:
        shares = sh[1]
        share_bar = share_bar_on_or_before(min(sh[0], bars[-1].date))
    pm, mcap = price_metrics(panel, q, bars, share_bar, shares, as_of)
    values |= pm
    return MetricSnapshot(as_of, mode, q, values, panel, _f(mcap))


async def evaluate(
    conn: asyncpg.Connection,
    cik: int,
    symbol: str | None,
    as_of: date,
    *,
    mode: Mode = Mode.PIT,
    source: str | None = None,
) -> MetricSnapshot:
    source = source or os.environ.get("ASOF_PRICE_SOURCE", "yfinance")
    panel = build_panel(await snapshot(conn, cik, panel_concepts(), as_of, mode=mode))
    bars: list[PriceBar] = []
    share_bar: PriceBar | None = None
    if symbol:
        bars = await bars_before(conn, symbol, as_of, 260, source)
        q, _ = fundamentals(panel, as_of)
        sh = _shares_at(panel, q) if q else None
        if sh and bars:
            share_bar = await bar_on_or_before(conn, symbol, min(sh[0], bars[-1].date), source)
    return compute(panel, as_of, mode, bars, lambda d: share_bar)


COMPUTED = set(FUNDAMENTAL) | (set(PRICE_METRICS) - NOT_HERE)
assert COMPUTED | NOT_HERE == set(FUNDAMENTAL_METRICS) | set(PRICE_METRICS)
