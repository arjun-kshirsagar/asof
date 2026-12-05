"""Evaluate spec conditions against a metric snapshot. A missing value never passes."""
from __future__ import annotations

import math
import operator
from datetime import date
from typing import Protocol

from core.metrics import FUNDAMENTAL, MetricSnapshot
from core.spec import Condition, EventCondition, FairValue, MetricCondition, Strategy
from core.valuation import margin_of_safety

OPS = {"<": operator.lt, "<=": operator.le, ">": operator.gt, ">=": operator.ge}


class EventLabels(Protocol):
    """Source of LLM filing labels (T16). The engine only asks; it never sees text."""

    def matches(self, cik: int, topic: str, label: str, as_of: date, within_days: int) -> bool: ...


class EventsUnavailable(RuntimeError):
    pass


def uses_events(spec: Strategy) -> bool:
    conds = [*spec.entry, *spec.exit, *(k.when for k in spec.kill_criteria)]
    return any(isinstance(c, EventCondition) for c in conds)


def values(cond: MetricCondition, snap: MetricSnapshot, fv: FairValue | None) -> list[float | None]:
    if cond.metric == "margin_of_safety":
        return [None if fv is None else margin_of_safety(snap, fv)]
    if cond.metric in FUNDAMENTAL:
        return snap.history(cond.metric, cond.for_quarters)
    return [snap.value(cond.metric)]


def holds(cond: Condition, snap: MetricSnapshot, fv: FairValue | None, cik: int,
          events: EventLabels | None = None) -> bool:
    if isinstance(cond, EventCondition):
        if events is None:
            raise EventsUnavailable("spec has event conditions but no event label source was given")
        return events.matches(cik, cond.topic, cond.label, snap.as_of, cond.within_days)
    return all(
        v is not None and not math.isnan(v) and OPS[cond.op](v, cond.value)
        for v in values(cond, snap, fv)
    )
