"""Stored filing labels, and the EventLabels source the backtester reads (T16).

Labels are produced ahead of time (python -m core.classifier label ...) and stored in
filing_labels. The backtester never calls an LLM: StoredLabels answers "was there a
`label` filing about `topic` for this company, public before `as_of`'s open and filed
within the last `within_days`?" with the same visibility rule as core.events.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta

import asyncpg

from core.classifier import Result
from core.events import session_open


async def save(conn: asyncpg.Connection, *, cik: int, accn: str, topic: str, variant: str, provider: str,
               model: str, result: Result, visible_at: datetime | None, filed: date) -> None:
    await conn.execute(
        """INSERT INTO filing_labels (cik, accn, topic, variant, provider, model, label, raw_label, quote,
                                      reason, status, truncated, visible_at, filed)
           VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14)
           ON CONFLICT (cik, accn, topic, variant, provider, model) DO UPDATE SET
             label = EXCLUDED.label, raw_label = EXCLUDED.raw_label, quote = EXCLUDED.quote,
             reason = EXCLUDED.reason, status = EXCLUDED.status, truncated = EXCLUDED.truncated,
             created_at = now()""",
        cik, accn, topic, variant, provider, model, result.label, result.raw_label, result.quote,
        result.reason, result.status, result.truncated, visible_at, filed)


class StoredLabels:
    """EventLabels over filing_labels for one variant/provider/model. Load once, then
    answer in memory (the backtester's protocol is synchronous)."""

    def __init__(self, rows: list[tuple[int, str, str, datetime | None, date]]):
        # (cik, topic, label) -> sorted [(visible_at or None, filed)]
        self._by: dict[tuple[int, str, str], list[tuple[datetime | None, date]]] = defaultdict(list)
        for cik, topic, label, visible_at, filed in rows:
            self._by[(cik, topic, label)].append((visible_at, filed))

    @classmethod
    async def load(cls, conn: asyncpg.Connection, *, variant: str, provider: str, model: str,
                   topics: list[str] | None = None) -> "StoredLabels":
        rows = await conn.fetch(
            """SELECT cik, topic, label, visible_at, filed FROM filing_labels
               WHERE variant = $1 AND provider = $2 AND model = $3 AND label IS NOT NULL
                 AND ($4::text[] IS NULL OR topic = ANY($4))""", variant, provider, model, topics)
        return cls([(r["cik"], r["topic"], r["label"], r["visible_at"], r["filed"]) for r in rows])

    def matches(self, cik: int, topic: str, label: str, as_of: date, within_days: int) -> bool:
        cutoff = session_open(as_of)
        earliest = as_of - timedelta(days=within_days)
        for visible_at, filed in self._by.get((cik, topic, label), ()):
            public = visible_at < cutoff if visible_at is not None else filed < as_of
            if public and filed >= earliest:
                return True
        return False
