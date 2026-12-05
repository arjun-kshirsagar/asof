"""The as-of query. This module is the whole defence against lookahead.

Two modes over the same table:

PIT    A value is visible at date D only if its filing date is strictly before D.
       EDGAR gives a filing *date* with no time, and many filings land after the
       close, so we only treat a value as usable from the next day.
       If a period was restated, you see the version that was public at D.

NAIVE  What most backtests do: a period is visible as soon as it ends, using the
       latest (restated) value in today's database. Both leaks at once:
       ~40 days of reporting lag and knowledge of later restatements.
"""
from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Sequence

import asyncpg


ANNUAL_FORMS = ("10-K", "10-K/A", "10-KT", "10-KT/A", "20-F", "20-F/A", "40-F", "40-F/A")


class Mode(StrEnum):
    PIT = "pit"
    NAIVE = "naive"


class Duration(StrEnum):
    QUARTER = "Q"
    ANNUAL = "FY"
    INSTANT = "instant"
    ANY = "any"


_DURATION_SQL = {
    Duration.QUARTER: "duration_days BETWEEN 80 AND 100",
    Duration.ANNUAL: "duration_days BETWEEN 350 AND 380",
    Duration.INSTANT: "period_start IS NULL",
    Duration.ANY: "TRUE",
}

_VISIBLE_SQL = {
    Mode.PIT: "filed < $3",
    Mode.NAIVE: "period_end < $3",
}


@dataclass(frozen=True, slots=True)
class Fact:
    concept: str
    period_start: date | None
    period_end: date
    value: Decimal
    filed: date
    accn: str
    form: str
    unit: str | None = None
    # snapshot() only: whether any visible version of this period came from an annual report.
    in_annual_report: bool | None = None


def _as_list(concepts: str | Sequence[str]) -> list[str]:
    return [concepts] if isinstance(concepts, str) else list(concepts)


def _query(mode: Mode, duration: Duration, *, limit: bool) -> str:
    # Concepts are a priority list (filers switch tags over time, e.g. Revenues ->
    # RevenueFromContractWithCustomerExcludingAssessedTax). For each period: prefer
    # the earliest concept in the list, then the latest filing visible in this mode.
    return f"""
        SELECT * FROM (
            SELECT DISTINCT ON (period_end)
                   concept, period_start, period_end, value, filed, accn, form
            FROM facts
            WHERE cik = $1
              AND concept = ANY($2::text[])
              AND {_VISIBLE_SQL[mode]}
              AND {_DURATION_SQL[duration]}
              AND ($4::text IS NULL OR unit = $4)
            ORDER BY period_end DESC, array_position($2::text[], concept), filed DESC, accn DESC
        ) t
        ORDER BY period_end DESC
        {"LIMIT $5" if limit else ""}
    """


async def history(
    conn: asyncpg.Connection,
    cik: int,
    concepts: str | Sequence[str],
    as_of: date,
    *,
    duration: Duration,
    mode: Mode = Mode.PIT,
    unit: str | None = "USD",
    n: int = 8,
) -> list[Fact]:
    """The last `n` periods of a concept, each valued as it was known at `as_of`. Newest first."""
    rows = await conn.fetch(
        _query(mode, duration, limit=True), cik, _as_list(concepts), as_of, unit, n
    )
    return [Fact(**dict(r)) for r in rows]


async def latest(
    conn: asyncpg.Connection,
    cik: int,
    concepts: str | Sequence[str],
    as_of: date,
    *,
    duration: Duration,
    mode: Mode = Mode.PIT,
    unit: str | None = "USD",
) -> Fact | None:
    """The most recent period of a concept visible at `as_of`, or None."""
    facts = await history(conn, cik, concepts, as_of, duration=duration, mode=mode, unit=unit, n=1)
    return facts[0] if facts else None


async def snapshot(
    conn: asyncpg.Connection,
    cik: int,
    concepts: Sequence[str],
    as_of: date,
    *,
    mode: Mode = Mode.PIT,
) -> list[Fact]:
    """Every period of every concept, each valued as it was known at `as_of`.

    One row per (concept, unit, period): the latest version visible in this mode.
    Concept priority and quarter derivation happen downstream, in core.metrics.
    """
    rows = await conn.fetch(
        f"""
        SELECT DISTINCT ON (concept, unit, period_start, period_end)
               concept, period_start, period_end, value, filed, accn, form, unit,
               bool_or(form = ANY($4::text[]))
                   OVER (PARTITION BY concept, unit, period_start, period_end) AS in_annual_report
        FROM facts
        WHERE cik = $1
          AND concept = ANY($2::text[])
          AND {_VISIBLE_SQL[mode]}
        ORDER BY concept, unit, period_start, period_end, filed DESC, accn DESC
        """,
        cik, list(concepts), as_of, list(ANNUAL_FORMS),
    )
    return [Fact(**dict(r)) for r in rows]


class FactHistory:
    """Every version of one company's facts, loaded once, for simulations that ask for
    many as-of dates. snapshot() applies exactly the rule of the SQL snapshot() above
    (tests/test_backtest.py checks they agree); keep the two in step.
    """

    def __init__(self, facts: Sequence[Fact]):
        groups: dict[tuple, list[Fact]] = {}
        for f in facts:
            groups.setdefault((f.concept, f.unit, f.period_start, f.period_end), []).append(f)
        self._groups = []
        for versions in groups.values():
            versions.sort(key=lambda f: (f.filed, f.accn))
            annual_prefix, seen = [], False
            for f in versions:
                seen = seen or f.form in ANNUAL_FORMS
                annual_prefix.append(seen)
            self._groups.append((versions, [f.filed for f in versions], annual_prefix))
        self._filed = sorted(f.filed for f in facts)
        self._ends = sorted(f.period_end for f in facts)

    @classmethod
    async def load(cls, conn: asyncpg.Connection, cik: int, concepts: Sequence[str]) -> "FactHistory":
        rows = await conn.fetch(
            """SELECT concept, period_start, period_end, value, filed, accn, form, unit
               FROM facts WHERE cik = $1 AND concept = ANY($2::text[])""",
            cik, list(concepts),
        )
        return cls([Fact(**dict(r)) for r in rows])

    def version_key(self, as_of: date, mode: Mode) -> int:
        """Changes exactly when the visible set of facts changes: a cache key for panels."""
        return bisect_left(self._filed if mode is Mode.PIT else self._ends, as_of)

    def snapshot(self, as_of: date, mode: Mode = Mode.PIT) -> list[Fact]:
        out = []
        for versions, filed, annual in self._groups:
            if mode is Mode.PIT:
                i = bisect_left(filed, as_of)  # versions filed strictly before as_of
                if i == 0:
                    continue
                f, in_annual = versions[i - 1], annual[i - 1]
            else:
                if versions[0].period_end >= as_of:
                    continue
                f, in_annual = versions[-1], annual[-1]
            out.append(replace(f, in_annual_report=in_annual))
        return out
