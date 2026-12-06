# Experiment 2: survivorship (current vs historical membership)

25 specs, 2016-01-04 to 2025-12-31. Plan: `research/exp2_plan.md`.

## Primary: equal-weight average of all specs

- CAGR: current 15.91%, historical 13.97%, gap +1.94 pp (95% CI +1.16 pp to +2.67 pp)
- Sharpe: current 0.91, historical 0.82, gap +0.10 (95% CI +0.06 to +0.14)
- Specs with current > historical: 17 of 25 (current < historical: 2); median gap +0.17 pp; CI excludes 0 for 5.
- Never traded in either mode: none.

![CAGR gap](cagr_gap.png)

## Per spec

| spec | trades cur/hist | CAGR current | CAGR historical | gap (95% CI) | Sharpe cur/hist |
|---|---|---|---|---|---|
| a06_beaten_down | 790/807 | 24.13% | 8.00% | +16.13 pp (+7.02 pp, +25.25 pp) | 1.06/0.45 |
| p10_drawdown_growth | 800/786 | 18.62% | 9.78% | +8.84 pp (+3.90 pp, +13.70 pp) | 0.93/0.56 |
| p15_daily_reversal | 6244/7043 | 19.84% | 13.38% | +6.46 pp (+0.92 pp, +11.51 pp) | 0.86/0.62 |
| a01_cheap_growth | 618/531 | 20.19% | 15.08% | +5.12 pp (+0.16 pp, +10.12 pp) | 1.01/0.82 |
| p23_fortress | 595/614 | 18.62% | 15.39% | +3.23 pp (+0.70 pp, +5.55 pp) | 0.95/0.79 |
| a04_balance_sheet | 441/484 | 13.79% | 11.46% | +2.33 pp (-0.62 pp, +5.26 pp) | 0.77/0.63 |
| p24_growth_streak_capex | 469/525 | 15.88% | 13.68% | +2.20 pp (-0.48 pp, +4.75 pp) | 0.87/0.74 |
| p14_compounders | 421/432 | 16.06% | 14.45% | +1.61 pp (-0.40 pp, +3.55 pp) | 0.83/0.77 |
| p02_growth_margin | 290/330 | 13.35% | 11.93% | +1.41 pp (-1.46 pp, +4.14 pp) | 0.81/0.73 |
| p17_mos_value | 580/553 | 21.07% | 19.80% | +1.27 pp (-0.40 pp, +3.00 pp) | 1.09/1.05 |
| a02_quality_expensive | 486/466 | 13.59% | 12.67% | +0.92 pp (-0.72 pp, +2.57 pp) | 0.82/0.78 |
| p04_roe_leverage | 385/368 | 14.57% | 13.91% | +0.65 pp (-0.81 pp, +2.19 pp) | 0.88/0.86 |
| p01_fcf_yield | 496/490 | 13.37% | 13.20% | +0.17 pp (-1.07 pp, +1.46 pp) | 0.83/0.82 |
| p26_pe_band | 416/428 | 15.14% | 14.98% | +0.16 pp (-1.18 pp, +1.39 pp) | 0.85/0.84 |
| p06_current_members_pb | 427/463 | 16.28% | 16.18% | +0.09 pp (-1.28 pp, +1.51 pp) | 0.88/0.86 |
| p08_ev_ebit_caps | 575/586 | 11.68% | 11.59% | +0.09 pp (-0.64 pp, +0.80 pp) | 0.66/0.66 |
| p05_pe_eps | 461/476 | 12.72% | 12.72% | +0.00 pp (-0.81 pp, +0.78 pp) | 0.72/0.71 |
| p11_normalized_pe | 730/730 | 14.72% | 14.72% | +0.00 pp (+0.00 pp, +0.00 pp) | 0.72/0.72 |
| p12_low_capex | 400/400 | 11.99% | 11.99% | +0.00 pp (+0.00 pp, +0.00 pp) | 0.73/0.73 |
| p20_fixed_fraction | 209/209 | 11.83% | 11.83% | +0.00 pp (+0.00 pp, +0.00 pp) | 0.75/0.75 |
| p21_cash_buffer | 347/347 | 10.99% | 10.99% | +0.00 pp (+0.00 pp, +0.00 pp) | 0.79/0.79 |
| a05_deteriorates | 421/421 | 14.69% | 14.69% | +0.00 pp (+0.00 pp, +0.00 pp) | 0.91/0.91 |
| a08_low_pe_consistent | 464/464 | 16.53% | 16.53% | +0.00 pp (+0.00 pp, +0.00 pp) | 0.86/0.86 |
| p09_buybacks | 426/451 | 15.85% | 16.41% | -0.56 pp (-1.73 pp, +0.62 pp) | 0.83/0.85 |
| p18_review_margin | 486/513 | 16.28% | 17.28% | -1.00 pp (-3.93 pp, +1.96 pp) | 0.94/0.93 |

## Index baseline (every priced member, equal weight)

- CAGR current 16.65%, historical 12.59%, gap +4.06 pp (95% CI +2.36 to +5.88 pp)
- Sharpe current 0.94, historical 0.75

## Data gap (lower-bound caveat)

Historical arm, index baseline run notes: `{"unresolved_member_days": 5805}`. Leavers without free prices can't be held in the historical arm, which biases it upward, so the gaps above understate survivorship.
