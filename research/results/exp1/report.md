# Experiment 1: data-timing leakage (NAIVE vs PIT)

33 specs, 2016-01-04 to 2025-12-31. Plan: `research/exp1_plan.md`.

## Primary: equal-weight average of all specs

- CAGR: NAIVE 12.01%, PIT 11.95%, gap +0.06 pp (95% CI -0.38 pp to +0.49 pp)
- Sharpe: NAIVE 0.86, PIT 0.85, gap +0.02 (95% CI -0.01 to +0.04)
- Specs with NAIVE > PIT: 19 of 33 (NAIVE < PIT: 13); median gap +0.13 pp; CI excludes 0 for 3.
- Never traded in either mode: p27_tsla_dcf.

![CAGR gap](cagr_gap.png)

## Per spec

| spec | trades N/P | CAGR NAIVE | CAGR PIT | gap (95% CI) | Sharpe N/P |
|---|---|---|---|---|---|
| a01_cheap_growth | 511/531 | 19.46% | 15.08% | +4.38 pp (+0.18 pp, +8.88 pp) | 0.94/0.82 |
| p15_daily_reversal | 7298/7043 | 16.80% | 13.38% | +3.42 pp (+0.77 pp, +6.32 pp) | 0.74/0.62 |
| p02_growth_margin | 326/330 | 14.61% | 11.93% | +2.68 pp (-0.64 pp, +5.90 pp) | 0.82/0.73 |
| p10_drawdown_growth | 819/786 | 12.21% | 9.78% | +2.43 pp (-0.39 pp, +5.31 pp) | 0.66/0.56 |
| a04_balance_sheet | 493/484 | 13.00% | 11.46% | +1.54 pp (-0.80 pp, +3.90 pp) | 0.72/0.63 |
| p13_big_tech_kill | 171/173 | 8.26% | 7.62% | +0.64 pp (-0.03 pp, +1.48 pp) | 0.86/0.80 |
| p01_fcf_yield | 497/490 | 13.66% | 13.20% | +0.46 pp (-2.51 pp, +3.40 pp) | 0.86/0.82 |
| p06_current_members_pb | 455/427 | 16.73% | 16.28% | +0.46 pp (-1.75 pp, +2.80 pp) | 0.89/0.88 |
| p11_normalized_pe | 635/730 | 15.14% | 14.72% | +0.42 pp (-2.06 pp, +2.65 pp) | 0.74/0.72 |
| p08_ev_ebit_caps | 579/586 | 11.96% | 11.59% | +0.37 pp (-2.85 pp, +3.75 pp) | 0.70/0.66 |
| a06_beaten_down | 744/807 | 8.36% | 8.00% | +0.35 pp (-1.98 pp, +2.79 pp) | 0.47/0.45 |
| p07_margin_streak | 162/159 | 9.42% | 9.13% | +0.29 pp (-0.08 pp, +0.76 pp) | 1.11/1.08 |
| p04_roe_leverage | 391/368 | 14.19% | 13.91% | +0.28 pp (-0.56 pp, +1.12 pp) | 0.87/0.86 |
| p14_compounders | 440/432 | 14.66% | 14.45% | +0.21 pp (-1.52 pp, +1.96 pp) | 0.77/0.77 |
| a02_quality_expensive | 472/466 | 12.84% | 12.67% | +0.16 pp (-1.02 pp, +1.34 pp) | 0.79/0.78 |
| a07_not_too_big | 93/91 | 3.99% | 3.86% | +0.13 pp (-0.03 pp, +0.33 pp) | 1.07/1.04 |
| p16_semis_cluster | 136/136 | 8.30% | 8.18% | +0.13 pp (-0.05 pp, +0.38 pp) | 1.18/1.16 |
| p22_staples_costs | 97/92 | 2.13% | 2.03% | +0.10 pp (-0.63 pp, +0.78 pp) | 0.48/0.50 |
| a03_undervalued | 78/77 | 3.92% | 3.85% | +0.06 pp (-0.00 pp, +0.17 pp) | 0.90/0.88 |
| p27_tsla_dcf | 0/0 | 0.00% | 0.00% | +0.00 pp (+0.00 pp, +0.00 pp) | 0.00/0.00 |
| p23_fortress | 589/614 | 15.33% | 15.39% | -0.06 pp (-2.06 pp, +1.84 pp) | 0.82/0.79 |
| p12_low_capex | 405/400 | 11.82% | 11.99% | -0.16 pp (-1.81 pp, +1.65 pp) | 0.73/0.73 |
| p09_buybacks | 449/451 | 16.20% | 16.41% | -0.20 pp (-3.15 pp, +2.58 pp) | 0.90/0.85 |
| p21_cash_buffer | 339/347 | 10.45% | 10.99% | -0.54 pp (-2.82 pp, +1.84 pp) | 0.78/0.79 |
| p19_banks | 67/68 | 3.77% | 4.49% | -0.71 pp (-1.89 pp, +0.24 pp) | 0.46/0.55 |
| p18_review_margin | 500/513 | 16.45% | 17.28% | -0.83 pp (-2.13 pp, +0.47 pp) | 0.91/0.93 |
| p26_pe_band | 402/428 | 13.69% | 14.98% | -1.29 pp (-5.13 pp, +2.28 pp) | 0.86/0.84 |
| a08_low_pe_consistent | 448/464 | 15.20% | 16.53% | -1.33 pp (-4.59 pp, +1.95 pp) | 0.80/0.86 |
| p05_pe_eps | 475/476 | 11.21% | 12.72% | -1.51 pp (-4.37 pp, +1.62 pp) | 0.63/0.71 |
| a05_deteriorates | 419/421 | 13.12% | 14.69% | -1.57 pp (-4.14 pp, +1.08 pp) | 0.86/0.91 |
| p20_fixed_fraction | 159/209 | 9.72% | 11.83% | -2.11 pp (-5.99 pp, +1.71 pp) | 0.67/0.75 |
| p24_growth_streak_capex | 522/525 | 11.56% | 13.68% | -2.13 pp (-5.51 pp, +1.18 pp) | 0.67/0.74 |
| p17_mos_value | 522/553 | 15.99% | 19.80% | -3.81 pp (-7.56 pp, -0.01 pp) | 0.89/1.05 |
