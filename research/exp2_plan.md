# Experiment 2: survivorship (analysis plan)

Written before any current-membership backtest was run.

## Question

How much do backtests flatter a strategy when the universe is today's S&P 500 members
for every past date (`membership: current`), instead of the members at each date
(`historical`)?

## Data decision (T08b, human, 2026-12-07)

Run on free data. yfinance has prices for only 45% of the companies that left the
index in 2015–2025. So the historical arm is itself partly survivorship-biased: leavers
without prices can't be bought. **The measured gap is therefore a lower bound** on the
true survivorship effect. The report gives the share of historical member-days that
couldn't be priced (`unresolved_member_days`).

## Design

- **Specs:**
  - the 25 gold specs from `evals/compiler/cases.yaml` that use the S&P 500 universe
    and have no event conditions (the same golds as Experiment 1, minus ticker-list
    specs, which membership doesn't affect)
  - one extra pre-registered baseline, `index_equal_weight`: every member with a
    1-month return above -100% (i.e. every priced member), equal weight, up to 500
    positions, monthly. It shows survivorship with no stock selection.
- **Runs:** each spec twice, `membership: historical` and `membership: current`. Mode
  PIT, window 2016-01-04 to 2025-12-31, capital 1,000,000. Nothing else changes. The
  historical PIT runs are shared with Experiment 1's PIT arm (same spec, mode and
  window).

## Metrics

The same as Experiment 1, with current − historical in place of NAIVE − PIT:
- per-spec CAGR and Sharpe gaps, with 95% paired circular block bootstrap CIs (block
  n^(1/3), 2,000 draws, seed 0)
- **primary:** the gap of the equal-weight average of the 25 golds
- reported separately: the index baseline gap
- the number of specs with a positive gap, the median gap, and the number whose CI
  excludes 0

**Chart:** a forest plot of the per-spec CAGR gaps (`research/results/exp2/cagr_gap.png`).

## Expectation (stated before running)

Current > historical, since today's members are, by construction, the survivors that
grew into the index. The gap should be clearest for the index baseline. Because
missing leaver prices bias the historical arm upward, the measured gap understates
the true one. A CI including 0 is reported as a null.

## Known limits

- The lower-bound issue above.
- `membership: current` resolves today's members to their latest company and price
  series for all dates (T12). Names that IPO'd after 2016 enter when they first have
  data.
