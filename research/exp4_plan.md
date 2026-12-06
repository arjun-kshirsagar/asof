# Experiment 4: strategy-iteration overfitting (pre-registered analysis plan)

Written and committed before any variant is compiled or backtested.

## Question

An LLM compiler makes it cheap to try many versions of an idea. If you try N and keep
the one with the best backtest, how much of its in-sample Sharpe survives on unseen
years, and does the deflated Sharpe ratio (DSR) flag the selection?

## Variants

- 5 base ideas, each a sentence template with a fixed grid of 20 parameter
  combinations, so 100 English variants. The grids are in `research/exp4_overfit.py`
  (`IDEAS`), written before any result:
  1. **value:** FCF yield entry 4–8%, exit 2 or 3%, monthly or quarterly rebalance
  2. **quality:** ROCE above 12–30%, debt/equity below 0.5 or 1, 10 or 30 positions
  3. **garp:** revenue growth above 5–20%, P/E below 15–40
  4. **rebound:** at least 20–50% below the 52-week high, revenue growth above 0–20%
  5. **cheap_buyback:** P/E below 10–20, share count change below 0 to -3%
- Every variant goes through the compiler (`compile_strategy`, verifier on), with the
  `claude-cli` provider (Claude Sonnet 5.5) and the model recorded. A variant whose
  compile doesn't end in `compiled` is excluded and counted; its spec is never
  hand-written.

## Backtests

One PIT run per compiled variant, 2016-01-04 to 2025-12-31, S&P 500 historical
membership, capital 1,000,000. Daily returns are split into:
- **in-sample (IS):** 2016-01-04 to 2021-12-31
- **holdout (OOS):** 2022-01-03 to 2025-12-31

The holdout continues the same portfolio. Its positions at the split were chosen from
data before it, so no future information enters. (The task text says 2015–2021; 2015
is the metrics' warm-up year, as in Experiments 1 and 2.)

## Selection and metrics

For each idea and each N in {1, 2, 5, 10, 20}:
- take the first N compiled variants in a random order, and pick the one with the
  highest IS Sharpe
- record its IS Sharpe, its OOS Sharpe and the decay (IS − OOS)
- compute its DSR on the IS returns, given the IS Sharpe ratios of all N trials
  (`core.stats.deflated_sharpe`), and, as a reference, its probabilistic Sharpe vs 0
  without deflation (PSR)

This is repeated over 500 random orders (seed 0). For each N the report gives the mean
over ideas and orders.

**CIs (95%):** bootstrap that resamples ideas (5) and orders, 2,000 draws, seed 0.

**Reference point:** the median variant's OOS Sharpe, i.e. what you'd expect without
selecting.

**Chart:** IS Sharpe of the pick, OOS Sharpe of the pick, and DSR, each against N
(`research/results/exp4/decay.png`).

## Expectation (stated before running)

The IS Sharpe of the pick rises with N, while its OOS Sharpe stays flat or falls, so
the decay grows with N. The DSR of the pick falls with N. Variants within an idea are
highly correlated, so the effective number of trials is below N, and the DSR, which
uses the dispersion of trial Sharpes, should be read with that in mind. A flat decay
is reported as is.
