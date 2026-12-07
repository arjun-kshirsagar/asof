# Compiler eval: claude-cli / sonnet

Run 20261207-110954_claude-cli_sonnet, cases 3 (hash 7a4c18fa759cd3f2), 15 LLM calls, 32,120 input / 15,213 output tokens (37,682 cached).

| metric | verifier on | verifier off |
|---|---|---|
| field accuracy (all fields) | 33.3% | 66.7% |
| field accuracy (fields the text sets) | 16.7% | 87.5% |
| exact spec | 33.3% | 66.7% |
| compiled / graded | 1 / 3 | 2 / 3 |
| backtest equivalent (of tested) | 33.3% | 66.7% |
| backtest untested (events) | 0 | 0 |
| clarification precision | 50.0% | 100.0% |
| clarification recall | 100.0% | 100.0% |
| inexpressible detected | 0 / 0 | 0 / 0 |

Exact spec, paired by case: verifier on right / off wrong: 0; on wrong / off right: 1; both right: 1; both wrong: 1.

## verifier on

- false asks (precise cases): p03_googl_meta_thesis
- missed questions (ambiguous cases): none
- inexpressible missed: none
- specs not exact (2):
  - p03_googl_meta_thesis (needs_clarification, equivalent=False): universe.kind, universe.tickers, universe.membership, rebalance, entry, exit, kill_criteria, fair_value.present, fair_value.normalize_years, fair_value.discount_rate, fair_value.my_growth, fair_value.horizon_years, fair_value.terminal_growth, sizing.method, sizing.max_positions, sizing.initial_weight, sizing.max_weight_per_name, sizing.max_adds, sizing.min_days_between_adds, sizing.max_weight_per_cluster, sizing.max_gross, sizing.clusters, costs.bps_per_side
  - a01_cheap_growth (needs_clarification, equivalent=False): universe.kind, universe.tickers, universe.membership, rebalance, entry, exit, kill_criteria, fair_value.present, fair_value.normalize_years, fair_value.discount_rate, fair_value.my_growth, fair_value.horizon_years, fair_value.terminal_growth, sizing.method, sizing.max_positions, sizing.initial_weight, sizing.max_weight_per_name, sizing.max_adds, sizing.min_days_between_adds, sizing.max_weight_per_cluster, sizing.max_gross, sizing.clusters, costs.bps_per_side

## verifier off

- false asks (precise cases): none
- missed questions (ambiguous cases): none
- inexpressible missed: none
- specs not exact (1):
  - a01_cheap_growth (needs_clarification, equivalent=False): universe.kind, universe.tickers, universe.membership, rebalance, entry, exit, kill_criteria, fair_value.present, fair_value.normalize_years, fair_value.discount_rate, fair_value.my_growth, fair_value.horizon_years, fair_value.terminal_growth, sizing.method, sizing.max_positions, sizing.initial_weight, sizing.max_weight_per_name, sizing.max_adds, sizing.min_days_between_adds, sizing.max_weight_per_cluster, sizing.max_gross, sizing.clusters, costs.bps_per_side
