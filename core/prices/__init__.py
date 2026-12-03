"""Daily price sources behind one interface.

Switching provider is a config change: set ASOF_PRICE_SOURCE (default "yfinance").
To add a provider, implement PriceSource and register it in SOURCES.

Note on adjusted prices: `adj_close` from any vendor is adjusted using splits and
dividends known *today*, so it is not point-in-time. That is fine for computing
returns. For price-level metrics (P/E, market cap) use `close` together with share
counts from core.pit.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Callable, Protocol


@dataclass(frozen=True, slots=True)
class Bar:
    date: date
    open: Decimal | None
    high: Decimal | None
    low: Decimal | None
    close: Decimal
    adj_close: Decimal
    volume: int | None


class PriceSource(Protocol):
    name: str

    async def get_bars(self, id: str, start: date, end: date) -> list[Bar]:
        """Daily bars for `id` (a ticker), with start and end both inclusive. Empty if unknown."""
        ...


def _yfinance() -> PriceSource:
    from core.prices.yf import YFinanceSource

    return YFinanceSource()


SOURCES: dict[str, Callable[[], PriceSource]] = {"yfinance": _yfinance}


def get_source(name: str | None = None) -> PriceSource:
    name = name or os.environ.get("ASOF_PRICE_SOURCE", "yfinance")
    try:
        return SOURCES[name]()
    except KeyError:
        raise ValueError(f"unknown price source {name!r}; known: {', '.join(SOURCES)}") from None
