# asof

A backtester for plain-English strategies that measures its own leakage.

> Backtests of plain-English and LLM-driven strategies overstate returns.
> Here's by how much, and here's a pipeline that doesn't.

## Layout

```
core/       PIT store, EDGAR ingester, as-of query, strategy spec   (built)
            backtester, compiler, filing classifier                 (days 3-5)
research/   leakage experiments -> the 3 charts
daily/      personal layer: theses, daily runner, digest, decision log
specs/      example strategy specs
```

## The one rule

`core/pit.py`: a fact is visible at date D only if it was **filed before D**.
`Mode.NAIVE` instead treats a period as known the day it ends, with today's
restated values. That's how most backtests work, and the gap between the two
modes is chart #1.

## Run

```bash
docker compose up -d                 # Postgres 16 on :5433
uv sync
uv run pytest                        # as-of tests run against real Postgres
uv run python -m core.db init
export SEC_USER_AGENT="Your Name you@example.com"   # SEC requires this
uv run python -m core.ingest.edgar --file data/seed_tickers.txt
```

## Known gaps (on purpose, for later days)

- 10-Q cash-flow items are year-to-date. Quarterly CFO/capex and Q4 values
  (= FY − 9M) are derived in the metrics layer, not stored.
- `filed` is a date with no time, so visibility starts the next day (conservative).
- The seed universe is today's large caps, which has survivorship bias. Day 2
  switches to historical S&P 500 membership.
