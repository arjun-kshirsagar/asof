# Experiment 4: strategy-iteration overfitting

72 of 100 variants compiled (claude-cli / claude-sonnet-5-5); IS 2016-01-04..2022-01-01, holdout 2022-01-01..2025-12-31. Plan: `research/exp4_plan.md`.

Pick the best in-sample Sharpe among N variants of an idea (mean over 5 ideas and 500 random orders; 95% CI resampling ideas and orders):

| N | IS Sharpe of pick | holdout Sharpe of pick | decay | DSR of pick | PSR of pick (no deflation) |
|---|---|---|---|---|---|
| 1 | 0.84 [0.69, 0.98] | 0.56 [0.37, 0.76] | +0.27 [+0.03, +0.51] | 0.97 [0.94, 0.99] | 0.97 |
| 2 | 0.89 [0.75, 1.02] | 0.56 [0.35, 0.73] | +0.33 [+0.11, +0.55] | 0.97 [0.95, 0.99] | 0.98 |
| 5 | 0.90 [0.77, 1.02] | 0.60 [0.36, 0.78] | +0.30 [+0.11, +0.49] | 0.97 [0.94, 0.99] | 0.98 |
| 10 | 0.92 [0.82, 1.03] | 0.61 [0.41, 0.78] | +0.31 [+0.15, +0.47] | 0.96 [0.94, 0.98] | 0.98 |
| 20 | 1.06 [1.06, 1.06] | 0.60 [0.60, 0.60] | +0.46 [+0.46, +0.46] | 0.99 [0.99, 0.99] | 0.99 |

Reference: median variant IS Sharpe 0.80, holdout 0.62. Rank correlation of IS and holdout Sharpe across all variants: +0.14.

![decay](decay.png)

## By idea (mean over orders)

| idea | N=1 IS/OOS | N=2 IS/OOS | N=5 IS/OOS | N=10 IS/OOS | N=20 IS/OOS |
|---|---|---|---|---|---|
| value | 0.97/0.72 | 1.00/0.71 | 1.03/0.70 | 1.05/0.67 | 1.06/0.60 |
| quality | 1.01/0.39 | 1.04/0.41 | n/a | n/a | n/a |
| garp | 0.87/0.59 | 0.93/0.57 | 1.00/0.63 | 1.01/0.73 | n/a |
| rebound | 0.61/0.34 | 0.68/0.34 | 0.75/0.33 | 0.79/0.33 | n/a |
| cheap_buyback | 0.74/0.78 | 0.78/0.76 | 0.82/0.72 | 0.85/0.73 | n/a |

Not compiled (excluded): quality_00 (needs_clarification), quality_02 (needs_clarification), quality_01 (needs_clarification), quality_04 (needs_clarification), quality_05 (needs_clarification), quality_06 (needs_clarification), quality_09 (needs_clarification), quality_08 (needs_clarification), quality_10 (needs_clarification), quality_12 (needs_clarification), quality_14 (needs_clarification), quality_07 (needs_clarification), quality_16 (needs_clarification), quality_17 (needs_clarification), quality_18 (needs_clarification), quality_19 (needs_clarification), garp_00 (needs_clarification), garp_06 (needs_clarification), garp_11 (needs_clarification), garp_08 (needs_clarification), garp_12 (needs_clarification), garp_16 (needs_clarification), garp_17 (needs_clarification), rebound_13 (needs_clarification), rebound_12 (needs_clarification), rebound_14 (needs_clarification), cheap_buyback_00 (needs_clarification), cheap_buyback_02 (needs_clarification)
