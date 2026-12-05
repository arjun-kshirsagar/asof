"""Strategy spec: the target the plain-English compiler produces, and the only
thing the backtester and daily evaluator read.

Deliberately small. A strategy the spec can't express is a compile failure, which
is better than a silent misreading.

Two rules are enforced in the schema, not left to convention:
  * Kill criteria may not reference price or valuation. A falling price is never
    evidence the thesis broke, and never on its own a reason to buy.
  * Entry on margin_of_safety requires a fair_value block to compute it from.
"""
from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

# Metrics from filings only (computed via core.pit, no price needed).
FUNDAMENTAL_METRICS = (
    "revenue_growth_yoy",
    "eps_growth_yoy",
    "fcf_growth_yoy",
    "operating_margin",
    "fcf_margin",
    "roce",
    "roe",
    "capex_to_cfo",
    "debt_to_equity",
    "interest_coverage",
    "share_count_change_yoy",
)
# Metrics that move with the share price.
PRICE_METRICS = (
    "pe_ttm",
    "pe_normalized",
    "ev_ebit",
    "fcf_yield",
    "pb",
    "margin_of_safety",
    "return_1m",
    "drawdown_52w",
)

MetricName = Literal[FUNDAMENTAL_METRICS + PRICE_METRICS]  # type: ignore[valid-type]
Op = Literal["<", "<=", ">", ">="]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class MetricCondition(_Strict):
    metric: MetricName
    op: Op
    value: float
    for_quarters: int = Field(1, ge=1, le=8, description="must hold for N consecutive quarters")

    @model_validator(mode="after")
    def _quarters_need_fundamentals(self):
        if self.for_quarters > 1 and self.metric in PRICE_METRICS:
            raise ValueError(f"for_quarters applies to fundamental metrics only, not '{self.metric}'")
        return self


class EventCondition(_Strict):
    """An LLM label on a filing, matched against a named topic. The LLM only labels; this rule decides."""

    topic: str = Field(..., min_length=3, description="e.g. 'core search ad growth'")
    label: Literal["intact", "at_risk", "broken"]
    within_days: int = Field(30, ge=1, le=365)


Condition = MetricCondition | EventCondition


class Universe(_Strict):
    kind: Literal["sp500", "tickers"]
    tickers: list[str] = []
    membership: Literal["historical", "current"] = "historical"

    @model_validator(mode="after")
    def _tickers(self):
        if self.kind == "tickers" and not self.tickers:
            raise ValueError("universe kind 'tickers' needs a ticker list")
        return self


class FairValue(_Strict):
    """Inputs for a reverse DCF: solve for the growth the price implies, compare with my_growth."""

    method: Literal["reverse_dcf"] = "reverse_dcf"
    # Only free cash flow to equity, valued against market cap. Owner earnings needs
    # maintenance capex (not reported) and NOPAT needs EV (low coverage); see core.valuation.
    cash_flow: Literal["fcf"] = "fcf"
    normalize_years: int = Field(3, ge=1, le=10, description="average base cash flow over N years")
    discount_rate: float = Field(..., gt=0, lt=0.3)
    my_growth: float = Field(..., gt=-0.5, lt=1.0, description="growth you believe, over horizon")
    horizon_years: int = Field(10, ge=3, le=20)
    terminal_growth: float = Field(0.03, ge=0, lt=0.06)

    @model_validator(mode="after")
    def _rates(self):
        if self.terminal_growth >= self.discount_rate:
            raise ValueError("terminal_growth must be below discount_rate")
        return self


class KillCriterion(_Strict):
    id: str = Field(..., pattern=r"^[a-z0-9_]+$")
    description: str
    when: Condition
    action: Literal["review", "exit"] = "review"

    @model_validator(mode="after")
    def _no_price(self):
        if isinstance(self.when, MetricCondition) and self.when.metric in PRICE_METRICS:
            raise ValueError(
                f"kill criterion '{self.id}' uses price metric '{self.when.metric}': "
                "kill criteria must be about the business, not the price"
            )
        return self


class Sizing(_Strict):
    method: Literal["equal_weight", "fixed_fraction"] = "equal_weight"
    max_positions: int = Field(20, ge=1, le=500)
    initial_weight: float = Field(0.03, gt=0, le=1)
    max_weight_per_name: float = Field(0.10, gt=0, le=1)
    max_adds: int = Field(2, ge=0, le=5)
    min_days_between_adds: int = Field(60, ge=0)
    clusters: dict[str, list[str]] = Field(default_factory=dict, description="names that are one bet")
    max_weight_per_cluster: float = Field(0.25, gt=0, le=1)
    max_gross: float = Field(1.0, gt=0, le=1)

    @model_validator(mode="after")
    def _caps(self):
        if not (self.initial_weight <= self.max_weight_per_name <= self.max_weight_per_cluster <= self.max_gross):
            raise ValueError("need initial_weight <= max_weight_per_name <= max_weight_per_cluster <= max_gross")
        return self


class Costs(_Strict):
    bps_per_side: float = Field(10.0, ge=0, le=500)


class Strategy(_Strict):
    name: str
    description: str = Field(..., description="the original plain-English text")
    universe: Universe
    rebalance: Literal["daily", "weekly", "monthly", "quarterly"] = "monthly"
    entry: list[Condition] = Field(..., min_length=1, description="all must hold")
    exit: list[Condition] = Field(default_factory=list, description="any triggers exit")
    kill_criteria: list[KillCriterion] = Field(default_factory=list)
    fair_value: FairValue | None = None
    sizing: Sizing = Sizing()
    costs: Costs = Costs()

    @model_validator(mode="after")
    def _consistency(self):
        uses_mos = any(
            isinstance(c, MetricCondition) and c.metric == "margin_of_safety"
            for c in [*self.entry, *self.exit]
        )
        if uses_mos and self.fair_value is None:
            raise ValueError("margin_of_safety needs a fair_value block")
        ids = [k.id for k in self.kill_criteria]
        if len(ids) != len(set(ids)):
            raise ValueError("kill criterion ids must be unique")
        return self


def load_spec(path: str | Path) -> Strategy:
    return Strategy.model_validate(yaml.safe_load(Path(path).read_text()))


def dump_spec(spec: Strategy) -> str:
    return yaml.safe_dump(spec.model_dump(mode="json", exclude_defaults=True), sort_keys=False)
