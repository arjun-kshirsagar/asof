# Experiment 3: LLM hindsight (masked vs unmasked)

Model: codex / codex-default. Sample 200 earnings 8-Ks. Plan: `research/exp3_plan.md`.

| | unmasked | masked |
|---|---|---|
| labelled with outcome | 193 | 193 |
| labels intact / at_risk / broken | 109 / 84 / 0 | 110 / 83 / 0 |
| IC (Spearman) [95% CI] | -0.003 [-0.133, +0.124] | -0.002 [-0.137, +0.131] |
| spread intact vs rest [95% CI] | +0.25% [-2.23%, +2.51%] | +0.15% [-2.45%, +2.50%] |

## Primary: IC(unmasked) − IC(masked), paired

-0.001 (95% CI -0.055 to +0.059), n = 193; share of bootstrap draws ≤ 0: 0.51.

## Secondary

- Spread difference: +0.09% (95% CI -0.73% to +1.09%).
- Label agreement between arms: 96%; 7 disagreements, of which the unmasked label moved toward the realized outcome in 3 (share 95% CI 14% to 86%).

![IC by arm](ic.png)

## By year (exploratory, not pre-registered)

| year | n | IC unmasked | IC masked |
|---|---|---|---|
| 2016 | 22 | -0.16 | -0.04 |
| 2017 | 22 | +0.32 | +0.24 |
| 2018 | 22 | +0.23 | +0.23 |
| 2019 | 21 | +0.11 | -0.02 |
| 2020 | 22 | -0.18 | -0.18 |
| 2021 | 19 | -0.10 | -0.10 |
| 2022 | 22 | -0.05 | -0.32 |
| 2023 | 22 | +0.01 | +0.01 |
| 2024 | 21 | +0.06 | +0.11 |
