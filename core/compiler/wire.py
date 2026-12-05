"""What the LLM fills in, and how it becomes a Strategy.

Structured outputs need every object closed (`additionalProperties: false`) and don't
support numeric or length constraints, so the LLM fills these "wire" models instead of
Strategy directly. Every field is required on the wire; `null` means "not stated, use
the spec default". to_strategy() drops the nulls and validates with the real Strategy
model, so every rule in core/spec.py (no price-based kill criteria, cap nesting, ...)
still applies, and its error messages go back to the drafter.
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from core.spec import MetricName, Op, Strategy


class _W(BaseModel):
    model_config = ConfigDict(extra="forbid")


class WireMetricCondition(_W):
    metric: MetricName
    op: Op
    value: float
    for_quarters: int | None


class WireEventCondition(_W):
    topic: str
    label: Literal["intact", "at_risk", "broken"]
    within_days: int | None


WireCondition = WireMetricCondition | WireEventCondition


class WireUniverse(_W):
    kind: Literal["sp500", "tickers"]
    tickers: list[str] | None
    membership: Literal["historical", "current"] | None


class WireKillCriterion(_W):
    id: str
    description: str
    when: WireCondition
    action: Literal["review", "exit"] | None


class WireFairValue(_W):
    cash_flow: Literal["fcf"] | None
    normalize_years: int | None
    discount_rate: float
    my_growth: float
    horizon_years: int | None
    terminal_growth: float | None


class WireCluster(_W):
    name: str
    tickers: list[str]


class WireSizing(_W):
    method: Literal["equal_weight", "fixed_fraction"] | None
    max_positions: int | None
    initial_weight: float | None
    max_weight_per_name: float | None
    max_adds: int | None
    min_days_between_adds: int | None
    clusters: list[WireCluster] | None
    max_weight_per_cluster: float | None
    max_gross: float | None


class WireCosts(_W):
    bps_per_side: float | None


class WireStrategy(_W):
    name: str
    universe: WireUniverse
    rebalance: Literal["daily", "weekly", "monthly", "quarterly"] | None
    entry: list[WireCondition]
    exit: list[WireCondition]
    kill_criteria: list[WireKillCriterion]
    fair_value: WireFairValue | None
    sizing: WireSizing | None
    costs: WireCosts | None


def _drop_none(x: Any) -> Any:
    if isinstance(x, dict):
        return {k: _drop_none(v) for k, v in x.items() if v is not None}
    if isinstance(x, list):
        return [_drop_none(v) for v in x]
    return x


def to_strategy(wire: WireStrategy, english: str) -> Strategy:
    """Raises pydantic.ValidationError with the spec's own messages if the draft is invalid."""
    d = _drop_none(wire.model_dump())
    sizing = d.get("sizing")
    if sizing and "clusters" in sizing:
        sizing["clusters"] = {c["name"]: c["tickers"] for c in sizing["clusters"]}
    d["description"] = english
    return Strategy.model_validate(d)


def from_strategy(spec: Strategy) -> dict:
    """A Strategy as a plain dict for prompts (defaults included, so nothing is hidden)."""
    return spec.model_dump(mode="json")


# Keys the structured-outputs JSON Schema subset rejects. Pydantic still enforces them
# when to_strategy() validates.
_UNSUPPORTED = {"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf",
                "minLength", "maxLength", "pattern", "minItems", "maxItems", "default", "title"}


def strict_schema(model: type[BaseModel]) -> dict:
    """JSON schema for structured outputs: every object closed, every property required."""
    def walk(node: Any) -> Any:
        if isinstance(node, dict):
            node = {k: walk(v) for k, v in node.items() if k not in _UNSUPPORTED}
            if node.get("type") == "object" or "properties" in node:
                node["additionalProperties"] = False
                node["required"] = list(node.get("properties", {}))
            return node
        if isinstance(node, list):
            return [walk(v) for v in node]
        return node
    return walk(model.model_json_schema())
