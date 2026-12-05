from pathlib import Path

import pytest
from pydantic import ValidationError

from core.spec import EventCondition, MetricCondition, Strategy, dump_spec, load_spec

EXAMPLE = Path(__file__).parents[1] / "specs/examples/big_tech_ai_capex.yaml"

BASE = {
    "name": "t",
    "description": "test",
    "universe": {"kind": "sp500"},
    "entry": [{"metric": "fcf_yield", "op": ">", "value": 0.05}],
}


def test_example_loads_and_round_trips():
    spec = load_spec(EXAMPLE)
    assert spec.sizing.clusters["us_big_tech_ads"] == ["GOOGL", "META"]
    assert isinstance(spec.kill_criteria[-1].when, EventCondition)
    assert isinstance(spec.kill_criteria[0].when, MetricCondition)
    import yaml
    assert Strategy.model_validate(yaml.safe_load(dump_spec(spec))) == spec


def test_kill_criteria_cannot_use_price():
    bad = {**BASE, "kill_criteria": [
        {"id": "down_a_lot", "description": "x", "when": {"metric": "drawdown_52w", "op": "<", "value": -0.3}}
    ]}
    with pytest.raises(ValidationError, match="not the price"):
        Strategy.model_validate(bad)


def test_margin_of_safety_requires_fair_value():
    bad = {**BASE, "entry": [{"metric": "margin_of_safety", "op": ">=", "value": 0.25}]}
    with pytest.raises(ValidationError, match="fair_value"):
        Strategy.model_validate(bad)


def test_unknown_fields_and_metrics_rejected():
    with pytest.raises(ValidationError):
        Strategy.model_validate({**BASE, "leverage": 3})
    with pytest.raises(ValidationError):
        Strategy.model_validate({**BASE, "entry": [{"metric": "vibes", "op": ">", "value": 1}]})


def test_sizing_caps_must_nest():
    with pytest.raises(ValidationError, match="initial_weight"):
        Strategy.model_validate({**BASE, "sizing": {"initial_weight": 0.2, "max_weight_per_name": 0.1}})


def test_terminal_growth_below_discount_rate():
    with pytest.raises(ValidationError, match="terminal_growth"):
        Strategy.model_validate({**BASE, "fair_value": {"discount_rate": 0.04, "my_growth": 0.1, "terminal_growth": 0.05}})


def test_for_quarters_only_on_fundamentals():
    with pytest.raises(ValidationError, match="fundamental metrics only"):
        Strategy.model_validate({**BASE, "entry": [{"metric": "pe_ttm", "op": "<", "value": 15, "for_quarters": 2}]})


def test_only_fcf_cash_flow():
    with pytest.raises(ValidationError):
        Strategy.model_validate({**BASE, "fair_value": {"discount_rate": 0.1, "my_growth": 0.1, "cash_flow": "nopat"}})
