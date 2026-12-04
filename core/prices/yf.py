from __future__ import annotations

import asyncio
import math
from datetime import date, timedelta
from decimal import Decimal

from core.prices import Bar


def _dec(x) -> Decimal | None:
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return None
    return Decimal(str(round(float(x), 6)))


def frame_to_bars(df) -> list[Bar]:
    """Convert a yfinance history() frame (auto_adjust=False) to Bars, dropping rows with no close."""
    bars: list[Bar] = []
    for ts, row in df.iterrows():
        close, adj = _dec(row.get("Close")), _dec(row.get("Adj Close"))
        if close is None or adj is None:
            continue
        vol = row.get("Volume")
        bars.append(
            Bar(
                date=ts.date(),
                open=_dec(row.get("Open")),
                high=_dec(row.get("High")),
                low=_dec(row.get("Low")),
                close=close,
                adj_close=adj,
                volume=None if vol is None or (isinstance(vol, float) and math.isnan(vol)) else int(vol),
            )
        )
    return bars


class YFinanceSource:
    """Yahoo via yfinance. Unknown or delisted symbols return []; rate limiting is retried
    with backoff and never reported as "no data"."""

    name = "yfinance"

    def __init__(self, max_retries: int = 5):
        self._max_retries = max_retries

    async def get_bars(self, id: str, start: date, end: date) -> list[Bar]:
        import yfinance as yf
        from yfinance.exceptions import (
            YFPricesMissingError, YFRateLimitError, YFTickerMissingError, YFTzMissingError,
        )

        def fetch():
            # yfinance's end is exclusive.
            return yf.Ticker(id.replace(".", "-")).history(
                start=start.isoformat(),
                end=(end + timedelta(days=1)).isoformat(),
                auto_adjust=False,
                actions=False,
                raise_errors=True,
            )

        for attempt in range(self._max_retries):
            try:
                df = await asyncio.to_thread(fetch)
            except (YFTzMissingError, YFPricesMissingError, YFTickerMissingError):
                return []
            except YFRateLimitError:
                await asyncio.sleep(10 * 2**attempt)
                continue
            return frame_to_bars(df) if df is not None and not df.empty else []
        raise RuntimeError(f"yfinance rate-limited on {id} after {self._max_retries} attempts")
