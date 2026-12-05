"""In-memory market data for a backtest: calendar, prices, universe resolution, facts.

Loaded once per run. Visibility rules still come from core.pit (FactHistory) and
from "bars strictly before the decision date" in the engine.
"""
from __future__ import annotations

import logging
from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

import asyncpg

from core.metrics import MetricSnapshot, PriceBar, compute
from core.metrics.panel import Panel, build_panel, panel_concepts
from core.pit import FactHistory, Mode

log = logging.getLogger("asof.backtest")
USABLE_PRICE_STATUS = ("ok", "partial")


@dataclass(frozen=True, slots=True)
class Security:
    ticker: str   # label as it was in the index / spec
    cik: int
    symbol: str   # price series symbol


@dataclass
class Series:
    dates: list[date]
    bars: list[PriceBar]
    opens: list[Decimal | None]

    def index_before(self, d: date) -> int:
        """Number of bars strictly before d."""
        return bisect_left(self.dates, d)

    def bars_before(self, d: date, n: int) -> list[PriceBar]:
        i = self.index_before(d)
        return self.bars[max(0, i - n):i]

    def on_or_before(self, d: date) -> PriceBar | None:
        i = bisect_right(self.dates, d)
        return self.bars[i - 1] if i else None

    def on(self, d: date) -> int | None:
        i = bisect_left(self.dates, d)
        return i if i < len(self.dates) and self.dates[i] == d else None

    def adj_open(self, i: int) -> Decimal:
        b, o = self.bars[i], self.opens[i]
        return b.adj_close if o is None or b.close == 0 else o * b.adj_close / b.close


async def trading_calendar(conn: asyncpg.Connection, start: date, end: date, source: str) -> list[date]:
    rows = await conn.fetch(
        "SELECT DISTINCT date FROM prices WHERE source = $1 AND date BETWEEN $2 AND $3 ORDER BY date",
        source, start, end,
    )
    return [r["date"] for r in rows]


async def load_prices(conn: asyncpg.Connection, symbols: list[str], source: str) -> dict[str, Series]:
    rows = await conn.fetch(
        """SELECT ticker, date, open, close, adj_close FROM prices
           WHERE ticker = ANY($1::text[]) AND source = $2 ORDER BY ticker, date""",
        symbols, source,
    )
    out: dict[str, Series] = {}
    for r in rows:
        s = out.setdefault(r["ticker"], Series([], [], []))
        s.dates.append(r["date"])
        s.bars.append(PriceBar(r["date"], r["close"], r["adj_close"]))
        s.opens.append(r["open"])
    return out


@dataclass
class Universe:
    """Index membership and ticker -> (cik, price symbol) resolution, held in memory."""

    members: list[tuple[str, date, date | None]]                       # (ticker, start, end)
    cik_rows: dict[str, list[tuple[date, date | None, date, int]]]     # ticker -> (start, end, membership_start, cik)
    symbols: dict[tuple[str, date], str]                               # (ticker, membership_start) -> symbol

    @classmethod
    async def load(cls, conn: asyncpg.Connection, source: str, index_name: str = "sp500") -> "Universe":
        members = [(r["ticker"], r["start_date"], r["end_date"]) for r in await conn.fetch(
            "SELECT ticker, start_date, end_date FROM index_membership WHERE index_name = $1", index_name)]
        cik_rows: dict[str, list] = {}
        for r in await conn.fetch(
            "SELECT ticker, start_date, end_date, membership_start, cik FROM ticker_cik WHERE cik IS NOT NULL"
        ):
            cik_rows.setdefault(r["ticker"], []).append(
                (r["start_date"], r["end_date"], r["membership_start"], r["cik"]))
        for rows in cik_rows.values():
            rows.sort()
        symbols = {(r["ticker"], r["membership_start"]): r["symbol"] for r in await conn.fetch(
            "SELECT ticker, membership_start, symbol FROM price_series WHERE source = $1 "
            "AND status = ANY($2::text[]) AND symbol IS NOT NULL",
            source, list(USABLE_PRICE_STATUS))}
        return cls(members, cik_rows, symbols)

    def members_at(self, d: date) -> list[str]:
        return sorted({t for t, s, e in self.members if s <= d and (e is None or e > d)})

    def resolve_at(self, ticker: str, d: date) -> Security | None:
        for start, end, mstart, cik in self.cik_rows.get(ticker, []):
            if start <= d and (end is None or end > d):
                sym = self.symbols.get((ticker, mstart))
                return Security(ticker, cik, sym) if sym else None
        return None

    def resolve_latest(self, ticker: str) -> Security | None:
        """The ticker's most recent company and price series, for use at any date."""
        for start, end, mstart, cik in reversed(self.cik_rows.get(ticker, [])):
            sym = self.symbols.get((ticker, mstart))
            if sym:
                return Security(ticker, cik, sym)
        return None


@dataclass
class SnapshotCache:
    """Metric snapshots per (security, date). Keeps the latest panel per company and
    rebuilds it only when a new fact becomes visible (runs move forward in time)."""

    conn: asyncpg.Connection
    prices: dict[str, Series]
    mode: Mode
    histories: dict[int, FactHistory] = field(default_factory=dict)
    panels: dict[int, tuple[int, Panel]] = field(default_factory=dict)  # cik -> (version, panel)

    async def history(self, cik: int) -> FactHistory:
        if cik not in self.histories:
            self.histories[cik] = await FactHistory.load(self.conn, cik, panel_concepts())
        return self.histories[cik]

    async def snapshot(self, sec: Security, d: date) -> MetricSnapshot:
        h = await self.history(sec.cik)
        version = h.version_key(d, self.mode)
        cached = self.panels.get(sec.cik)
        if cached and cached[0] == version:
            panel = cached[1]
        else:
            panel = build_panel(h.snapshot(d, self.mode))
            self.panels[sec.cik] = (version, panel)
        series = self.prices.get(sec.symbol)
        bars = series.bars_before(d, 260) if series else []
        return compute(panel, d, self.mode, bars, series.on_or_before if series else (lambda _: None))
