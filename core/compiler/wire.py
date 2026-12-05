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


class WireCondition(_W):
    """Flat on purpose: a union of two condition types made the compiled grammar too large."""
    kind: Literal["metric", "event"]
    metric: MetricName | None
    op: Op | None
    value: float | None
    for_quarters: int | None
    topic: str | None
    label: Literal["intact", "at_risk", "broken"] | None
    within_days: int | None


class WireUniverse(_W):
    kind: Literal["sp500", "tickers"]
    tickers: list[str]
    membership: Literal["historical", "current"]


class WireKillCriterion(_W):
    id: str
    description: str
    when: WireCondition
    action: Literal["review", "exit"]


class WireFairValue(_W):
    normalize_years: int
    discount_rate: float
    my_growth: float
    horizon_years: int
    terminal_growth: float


class WireCluster(_W):
    name: str
    tickers: list[str]


class WireSizing(_W):
    method: Literal["equal_weight", "fixed_fraction"]
    max_positions: int
    initial_weight: float
    max_weight_per_name: float
    max_adds: int
    min_days_between_adds: int
    clusters: list[WireCluster]
    max_weight_per_cluster: float
    max_gross: float


class WireStrategy(_W):
    """Optional blocks are nullable as a whole (null = all defaults); inside a block every
    field is explicit, which keeps the grammar small and leaves nothing implicit."""
    name: str
    universe: WireUniverse
    rebalance: Literal["daily", "weekly", "monthly", "quarterly"]
    entry: list[WireCondition]
    exit: list[WireCondition]
    kill_criteria: list[WireKillCriterion]
    fair_value: WireFairValue | None
    sizing: WireSizing | None
    bps_per_side: float


def _condition(c: dict) -> dict:
    if c["kind"] == "metric":
        keys = ("metric", "op", "value", "for_quarters")
    else:
        keys = ("topic", "label", "within_days")
    return {k: c[k] for k in keys if c.get(k) is not None}


def _drop_none(x: Any) -> Any:
    if isinstance(x, dict):
        return {k: _drop_none(v) for k, v in x.items() if v is not None}
    if isinstance(x, list):
        return [_drop_none(v) for v in x]
    return x


def to_strategy(wire: WireStrategy, english: str) -> Strategy:
    """Raises pydantic.ValidationError with the spec's own messages if the draft is invalid."""
    d = wire.model_dump()
    d["entry"] = [_condition(c) for c in d["entry"]]
    d["exit"] = [_condition(c) for c in d["exit"]]
    for k in d["kill_criteria"]:
        k["when"] = _condition(k["when"])
    if d["sizing"] is not None:
        d["sizing"]["clusters"] = {c["name"]: c["tickers"] for c in d["sizing"]["clusters"]}
    d["costs"] = {"bps_per_side": d.pop("bps_per_side")}
    d["description"] = english
    return Strategy.model_validate(_drop_none(d))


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
