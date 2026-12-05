"""Daily backtester for Strategy specs, in PIT or NAIVE mode.

    result = await run(conn, spec, date(2015, 1, 1), date(2025, 12, 31), mode=Mode.PIT)

Timing. On a rebalance day D, every decision uses data visible before D (filings
filed before D, prices strictly before D). Trades execute at D's open (adjusted to the
same basis as adj_close). Positions are marked at each day's adjusted close.

Order of operations on a rebalance day:
  1. Held names: sell on a kill criterion with action=exit, any exit condition, or
     leaving the universe. A kill criterion with action=review blocks adds only (there
     is no human in a backtest to review).
  2. Candidates (in universe, not held): all entry conditions hold and no kill
     criterion is triggered. Ranked by market cap, largest first (deterministic and
     liquid; the spec has no ranking field).
  3. Sizing:
     fixed_fraction  new buys at initial_weight; adds of initial_weight for held names
                     whose entry still holds (max_adds, min_days_between_adds); trims to
                     max_weight_per_name and cluster caps.
     equal_weight    held + new names (up to max_positions) rebalanced to equal weight,
                     capped per name and per cluster; adds don't apply. Drift smaller
                     than REBALANCE_BAND of equity is left alone.
     Every buy is limited by cash, max_gross and cluster caps. Costs are bps_per_side
     of traded notional.

Delisted names: if a held symbol has no bar for MISSING_DAYS trading days, it is sold at
its last price. Real delisting proceeds (acquisition premium, or -100% in bankruptcy)
are unknown here, which biases results in both directions.
"""
from __future__ import annotations

import logging
import os
from collections import Counter
from dataclasses import dataclass, field
from datetime import date

import asyncpg

from core.backtest.data import Security, SnapshotCache, Universe, load_prices, trading_calendar
from core.backtest.rules import EventLabels, EventsUnavailable, holds, uses_events
from core.pit import Mode
from core.spec import Strategy

log = logging.getLogger("asof.backtest")
MISSING_DAYS = 5
EPS = 1e-9
REBALANCE_BAND = 0.005  # equal_weight: skip rebalancing trades smaller than this weight


@dataclass
class Position:
    sec: Security
    units: float
    entry_date: date
    last_price: float
    adds: int = 0
    last_add: date | None = None
    missing_days: int = 0


@dataclass(frozen=True, slots=True)
class Trade:
    date: date
    ticker: str
    symbol: str
    cik: int
    side: str          # buy | add | sell | trim
    units: float
    price: float
    notional: float
    cost: float
    reason: str


@dataclass
class BacktestResult:
    spec: str
    mode: Mode
    equity: list[tuple[date, float]] = field(default_factory=list)
    trades: list[Trade] = field(default_factory=list)
    rebalances: list[date] = field(default_factory=list)
    notes: Counter = field(default_factory=Counter)

    def daily_returns(self) -> list[float]:
        e = [v for _, v in self.equity]
        return [b / a - 1 for a, b in zip(e, e[1:])]

    def total_return(self) -> float:
        return self.equity[-1][1] / self.equity[0][1] - 1 if self.equity else 0.0


def rebalance_days(calendar: list[date], freq: str) -> list[date]:
    def period(d: date):
        return {"daily": d, "weekly": d.isocalendar()[:2], "monthly": (d.year, d.month),
                "quarterly": (d.year, (d.month - 1) // 3)}[freq]
    out, last = [], None
    for d in calendar:
        p = period(d)
        if p != last:
            out.append(d)
            last = p
    return out


class Simulation:
    def __init__(self, spec: Strategy, mode: Mode, universe: Universe, cache: SnapshotCache,
                 capital: float, end: date, events: EventLabels | None):
        self.spec, self.mode, self.universe, self.cache = spec, mode, universe, cache
        self.events = events
        self.cash = capital
        self.positions: dict[int, Position] = {}  # by cik
        self.result = BacktestResult(spec.name, mode)
        self.cluster_of = {t: c for c, ts in spec.sizing.clusters.items() for t in ts}
        self.bps = spec.costs.bps_per_side / 1e4
        self._fixed = None
        if spec.universe.kind == "sp500" and spec.universe.membership == "current":
            self._fixed = [s for t in universe.members_at(end) if (s := universe.resolve_latest(t))]

    # -- universe --------------------------------------------------------------------
    def securities_at(self, d: date) -> list[Security]:
        u = self.spec.universe
        if self._fixed is not None:
            secs = self._fixed
        elif u.kind == "sp500":
            secs = []
            for t in self.universe.members_at(d):
                s = self.universe.resolve_at(t, d)
                if s is None:
                    self.result.notes["unresolved_member_days"] += 1
                else:
                    secs.append(s)
        else:
            secs = [s for t in u.tickers if (s := self.universe.resolve_at(t, d) or self.universe.resolve_latest(t))]
        # One company can have several tickers (GOOG/GOOGL): keep one, preferring prices.
        by_cik: dict[int, Security] = {}
        for s in sorted(secs, key=lambda s: (s.symbol not in self.cache.prices, s.ticker)):
            by_cik.setdefault(s.cik, s)
        return list(by_cik.values())

    # -- prices ----------------------------------------------------------------------
    def open_price(self, sec: Security, d: date) -> float | None:
        s = self.cache.prices.get(sec.symbol)
        i = s.on(d) if s else None
        return None if i is None else float(s.adj_open(i))

    def close_price(self, sec: Security, d: date) -> float | None:
        s = self.cache.prices.get(sec.symbol)
        i = s.on(d) if s else None
        return None if i is None else float(s.bars[i].adj_close)

    def equity_at_open(self, d: date) -> float:
        total = self.cash
        for p in self.positions.values():
            px = self.open_price(p.sec, d)
            total += p.units * (px if px is not None else p.last_price)
        return total

    # -- trading ---------------------------------------------------------------------
    def _trade(self, d: date, sec: Security, units: float, price: float, side: str, reason: str) -> None:
        notional = units * price
        cost = abs(notional) * self.bps
        self.cash -= notional + cost
        self.result.trades.append(Trade(d, sec.ticker, sec.symbol, sec.cik, side, units, price, notional, cost, reason))

    def sell_all(self, d: date, cik: int, price: float, reason: str) -> None:
        p = self.positions.pop(cik)
        self._trade(d, p.sec, -p.units, price, "sell", reason)

    def buy_weight(self, d: date, sec: Security, weight: float, price: float, equity: float,
                   side: str, reason: str) -> float:
        notional = min(weight * equity, max(0.0, self.cash) / (1 + self.bps))
        if notional <= EPS * equity:
            return 0.0
        units = notional / price
        self._trade(d, sec, units, price, side, reason)
        p = self.positions.get(sec.cik)
        if p is None:
            self.positions[sec.cik] = Position(sec, units, d, price)
        else:
            p.units += units
            p.adds += 1
            p.last_add = d
        return notional / equity

    def weights(self, d: date, equity: float) -> dict[int, float]:
        out = {}
        for cik, p in self.positions.items():
            px = self.open_price(p.sec, d)
            out[cik] = p.units * (px if px is not None else p.last_price) / equity
        return out

    def room(self, sec: Security, w: dict[int, float]) -> float:
        """How much weight this name may still take under cluster and gross caps."""
        s = self.spec.sizing
        gross = s.max_gross - sum(w.values())
        cluster = self.cluster_of.get(sec.ticker)
        if cluster is None:
            return gross
        in_cluster = sum(x for cik, x in w.items() if self.cluster_of.get(self.positions[cik].sec.ticker) == cluster)
        return min(gross, s.max_weight_per_cluster - in_cluster)

    # -- one rebalance ---------------------------------------------------------------
    async def rebalance(self, d: date) -> None:
        spec, s = self.spec, self.spec.sizing
        fv = spec.fair_value
        self.result.rebalances.append(d)
        universe = {sec.cik: sec for sec in self.securities_at(d)}

        review: set[int] = set()
        for cik, p in list(self.positions.items()):
            px = self.open_price(p.sec, d)
            if px is None:
                continue  # can't trade today; the missing-data rule handles dead series
            snap = await self.cache.snapshot(p.sec, d)
            fired = [k for k in spec.kill_criteria if holds(k.when, snap, fv, cik, self.events)]
            if any(k.action == "exit" for k in fired):
                self.sell_all(d, cik, px, "kill:" + next(k.id for k in fired if k.action == "exit"))
            elif any(holds(c, snap, fv, cik, self.events) for c in spec.exit):
                self.sell_all(d, cik, px, "exit")
            elif cik not in universe:
                self.sell_all(d, cik, px, "left_universe")
            elif fired:
                review.add(cik)

        candidates, entry_ok = [], set()
        for cik, sec in universe.items():
            if self.open_price(sec, d) is None:
                continue
            snap = await self.cache.snapshot(sec, d)
            if all(holds(c, snap, fv, cik, self.events) for c in spec.entry) and not any(
                holds(k.when, snap, fv, cik, self.events) for k in spec.kill_criteria
            ):
                entry_ok.add(cik)
                if cik not in self.positions:
                    candidates.append((-(snap.market_cap or 0.0), sec.ticker, sec))
        candidates.sort(key=lambda c: (c[0], c[1]))
        new = [sec for _, _, sec in candidates[: max(0, s.max_positions - len(self.positions))]]

        equity = self.equity_at_open(d)
        if equity <= 0:
            return
        if s.method == "equal_weight":
            self._equal_weight(d, equity, new, review)
        else:
            self._fixed_fraction(d, equity, new, review, entry_ok)

    def _fixed_fraction(self, d, equity, new, review, entry_ok) -> None:
        s = self.spec.sizing
        w = self.weights(d, equity)
        for cik, x in list(w.items()):  # trims first: they free cash
            p = self.positions[cik]
            px = self.open_price(p.sec, d)
            if px and x > s.max_weight_per_name + 1e-6:
                units = (x - s.max_weight_per_name) * equity / px
                p.units -= units
                self._trade(d, p.sec, -units, px, "trim", "max_weight_per_name")
                w[cik] = s.max_weight_per_name
        for cik, p in list(self.positions.items()):
            since = (d - (p.last_add or p.entry_date)).days
            if (cik in entry_ok and cik not in review and p.adds < s.max_adds
                    and since >= s.min_days_between_adds and (px := self.open_price(p.sec, d))):
                want = min(s.initial_weight, s.max_weight_per_name - w[cik], self.room(p.sec, w))
                if want > 1e-6:
                    w[cik] += self.buy_weight(d, p.sec, want, px, equity, "add", "entry_holds")
        for sec in new:
            want = min(s.initial_weight, s.max_weight_per_name, self.room(sec, w))
            if want > 1e-6:
                got = self.buy_weight(d, sec, want, self.open_price(sec, d), equity, "buy", "entry")
                if got:
                    w[sec.cik] = got

    def _equal_weight(self, d, equity, new, review) -> None:
        s = self.spec.sizing
        names = [p.sec for p in self.positions.values()] + new
        if not names:
            return
        base = min(s.max_gross / len(names), s.max_weight_per_name)
        target = {sec.cik: base for sec in names}
        by_cluster: dict[str, list[int]] = {}
        for sec in names:
            if (c := self.cluster_of.get(sec.ticker)) is not None:
                by_cluster.setdefault(c, []).append(sec.cik)
        for ciks in by_cluster.values():
            if base * len(ciks) > s.max_weight_per_cluster:
                for cik in ciks:
                    target[cik] = s.max_weight_per_cluster / len(ciks)
        w = self.weights(d, equity)
        for cik in review:
            target[cik] = min(target[cik], w.get(cik, 0.0))
        secs = {sec.cik: sec for sec in names}
        for cik, sec in secs.items():  # sells first
            px = self.open_price(sec, d)
            if px and w.get(cik, 0.0) > target[cik] + REBALANCE_BAND:
                units = (w[cik] - target[cik]) * equity / px
                self.positions[cik].units -= units
                self._trade(d, sec, -units, px, "trim", "rebalance")
        for cik, sec in secs.items():
            px = self.open_price(sec, d)
            gap = target[cik] - w.get(cik, 0.0)
            if px and (gap > REBALANCE_BAND or (cik not in self.positions and gap > 1e-6)):
                held = cik in self.positions
                self.buy_weight(d, sec, gap, px, equity, "add" if held else "buy", "rebalance" if held else "entry")
                if held:  # rebalancing toward target is not a discretionary add
                    self.positions[cik].adds -= 1

    # -- end of day ------------------------------------------------------------------
    def mark(self, d: date) -> None:
        for cik, p in list(self.positions.items()):
            px = self.close_price(p.sec, d)
            if px is not None:
                p.missing_days, p.last_price = 0, px
            else:
                p.missing_days += 1
                if p.missing_days >= MISSING_DAYS:
                    self.sell_all(d, cik, p.last_price, "no_data")
                    self.result.notes["no_data_exits"] += 1
        total = self.cash + sum(p.units * p.last_price for p in self.positions.values())
        self.result.equity.append((d, total))


async def run(
    conn: asyncpg.Connection,
    spec: Strategy,
    start: date,
    end: date,
    *,
    mode: Mode = Mode.PIT,
    capital: float = 1_000_000.0,
    source: str | None = None,
    events: EventLabels | None = None,
) -> BacktestResult:
    if uses_events(spec) and events is None:
        raise EventsUnavailable(f"spec '{spec.name}' uses event conditions; pass an EventLabels source (T16)")
    source = source or os.environ.get("ASOF_PRICE_SOURCE", "yfinance")
    calendar = await trading_calendar(conn, start, end, source)
    if not calendar:
        raise ValueError(f"no trading days with prices from {source} between {start} and {end}")
    universe = await Universe.load(conn, source)
    if spec.universe.kind == "tickers":
        tickers = set(spec.universe.tickers)
    else:
        tickers = {t for t, s, e in universe.members if s <= end and (e is None or e > start)}
    symbols = sorted({sym for (t, _), sym in universe.symbols.items() if t in tickers})
    prices = await load_prices(conn, symbols, source)
    sim = Simulation(spec, mode, universe, SnapshotCache(conn, prices, mode), capital, end, events)
    rebal = set(rebalance_days(calendar, spec.rebalance))
    for d in calendar:
        if d in rebal:
            await sim.rebalance(d)
        sim.mark(d)
    log.info("%s %s: %d trades, total return %.1f%%", spec.name, mode, len(sim.result.trades),
             100 * sim.result.total_return())
    return sim.result
