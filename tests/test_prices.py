from datetime import date
from decimal import Decimal

import pandas as pd
import pytest

from core.prices import Bar, get_source
from core.prices.ingest import ingest, upsert_bars
from core.prices.yf import frame_to_bars


def bar(d, close, adj=None):
    c = Decimal(close)
    return Bar(date=d, open=c, high=c, low=c, close=c, adj_close=Decimal(adj or close), volume=100)


class FakeSource:
    name = "fake"

    def __init__(self, data):
        self.data = data

    async def get_bars(self, id, start, end):
        return [b for b in self.data.get(id, []) if start <= b.date <= end]


def test_frame_to_bars_drops_missing_closes():
    idx = pd.DatetimeIndex(["2024-01-02", "2024-01-03"], tz="America/New_York")
    df = pd.DataFrame(
        {"Open": [1.0, 2.0], "High": [1.5, 2.5], "Low": [0.5, 1.5],
         "Close": [1.2, float("nan")], "Adj Close": [1.1, 2.0], "Volume": [10, 20]},
        index=idx,
    )
    bars = frame_to_bars(df)
    assert len(bars) == 1
    assert bars[0].date == date(2024, 1, 2) and bars[0].adj_close == Decimal("1.1") and bars[0].volume == 10


def test_unknown_source_rejected():
    with pytest.raises(ValueError, match="unknown price source"):
        get_source("nope")


async def test_upsert_is_idempotent_and_refreshes_adjustments(conn):
    bars = [bar(date(2024, 1, 2), "100"), bar(date(2024, 1, 3), "101")]
    await upsert_bars(conn, "ABC", "fake", bars)
    await upsert_bars(conn, "ABC", "fake", bars)
    assert await conn.fetchval("SELECT count(*) FROM prices") == 2

    # Vendor re-adjusts history after a dividend: same row, new adj_close.
    await upsert_bars(conn, "ABC", "fake", [bar(date(2024, 1, 2), "100", "98.5")])
    assert await conn.fetchval("SELECT count(*) FROM prices") == 2
    assert await conn.fetchval("SELECT adj_close FROM prices WHERE date = '2024-01-02'") == Decimal("98.5")


async def test_ingest_respects_range_and_reports_empty(conn):
    class OnePool:  # minimal stand-in for asyncpg.Pool.acquire()
        def acquire(self):
            outer = conn
            class Ctx:
                async def __aenter__(self): return outer
                async def __aexit__(self, *a): pass
            return Ctx()

    src = FakeSource({"ABC": [bar(date(2023, 12, 29), "1"), bar(date(2024, 1, 2), "2")]})
    res = await ingest(OnePool(), src, ["ABC", "GONE"], date(2024, 1, 1), date(2024, 12, 31), concurrency=1)
    assert res == {"ABC": 1, "GONE": 0}
