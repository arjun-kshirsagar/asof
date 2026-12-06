# Experiment 1: data-timing leakage (analysis plan)

Written before any NAIVE backtest was run (T12 deliberately ran PIT only).

## Question

How much do backtest results inflate when fundamentals are used as of their period end
and in their latest restated form (NAIVE), instead of as filed (PIT)?

## Design

- **Specs:** every gold spec in `evals/compiler/cases.yaml` (precise cases, plus the
  post-answer golds of the ambiguous cases) that has no event conditions. Event
  conditions would need filing labels, and that's a different leak (Experiment 3).
  That gives 33 specs. They were written for the compiler eval, before this
  experiment, and weren't chosen for their returns.
- **Window:** 2016-01-04 to 2025-12-31. 2015 data warms up the TTM and YoY metrics.
- **Runs:** each spec twice, `Mode.NAIVE` and `Mode.PIT`, with the same everything
  else (capital 1,000,000, the spec's own universe, rebalance, sizing and costs).
  Prices are the same in both modes; only the fundamentals differ.
- No parameter is tuned and no spec is dropped after seeing results.

## Metrics

Per spec and mode: CAGR, annualized Sharpe, max drawdown and number of trades.

**Per-spec gap:** NAIVE minus PIT for CAGR and for Sharpe, with 95% CIs from a paired
circular block bootstrap of the two daily return series (`core.stats.paired_block_bootstrap`,
block n^(1/3), 2,000 draws, seed 0).

**Primary result:** the CAGR and Sharpe gap of an equal-weight average of all 33
specs' daily returns (NAIVE average vs PIT average), with the same bootstrap. Also
reported:
- the number of specs with a positive gap
- the median per-spec gap
- the number of specs whose CI excludes 0

Specs that never trade in either mode stay in the average (their gap is 0) and are
listed.

**Chart:** a forest plot of the per-spec CAGR gaps with CIs, plus the aggregate
(`research/results/exp1/cagr_gap.png`).

## Expectation (stated before running)

NAIVE should beat PIT on average, because it sees fundamentals up to about 1–3 months
earlier (period end vs filing date) and in restated form. The gap should be largest
for growth-filtered specs, where the timing of a quarter's number decides entry.
Some specs may show a negative gap, which happens when early information hurts. If
the average gap's CI includes 0, that is the result, reported as such.

## Known limits

- Both modes share the T08b survivorship gap: delisted names lack prices. That affects
  the level of returns but not, to first order, the NAIVE − PIT difference.
- The specs overlap (many use the S&P 500 and fcf_yield), so they are not independent
  tests. The aggregate CI comes from the time series, not from the number of specs.
