"""The as-of rule, tested on a hand-built timeline:

    Q1 2023 revenue  100   filed 2023-05-01   (original)
    Q1 2023 revenue   90   filed 2024-05-01   (restated, as a comparative)
    H1 2023 revenue  210   filed 2023-08-01   (YTD, must not count as a quarter)
    Q2 2023 revenue  110   filed 2023-08-01
    Q3 2023 revenue  120   filed 2023-11-01   (tagged under the newer ASC 606 concept)
"""
import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from core.concepts import CONCEPTS
from core.ingest.edgar import FactRow, parse_companyfacts, upsert_company, upsert_facts
from core.pit import Duration, Mode, history, latest

CIK = 1234
PAYLOAD = json.loads((Path(__file__).parent / "fixtures/companyfacts_small.json").read_text())
Q3 = FactRow(
    cik=CIK, taxonomy="us-gaap", concept="RevenueFromContractWithCustomerExcludingAssessedTax",
    unit="USD", period_start=date(2023, 7, 1), period_end=date(2023, 9, 30), value=Decimal(120),
    accn="0001-23-000004", form="10-Q", fy=2023, fp="Q3", filed=date(2023, 11, 1), frame=None,
)
REV = CONCEPTS["revenue"]
Q = Duration.QUARTER


@pytest.fixture
async def db(conn):
    await upsert_company(conn, CIK, "EXMP", "Example Corp")
    await upsert_facts(conn, parse_companyfacts(PAYLOAD) + [Q3])
    return conn


async def val(db, as_of, mode=Mode.PIT):
    f = await latest(db, CIK, REV, as_of, duration=Q, mode=mode)
    return None if f is None else int(f.value)


async def test_nothing_visible_before_filing(db):
    assert await val(db, date(2023, 4, 15)) is None


async def test_naive_sees_period_as_soon_as_it_ends_and_with_restated_value(db):
    # The quarter ended 2023-03-31 but wasn't filed until 2023-05-01, and 90 is a 2024 restatement.
    assert await val(db, date(2023, 4, 15), Mode.NAIVE) == 90


async def test_filing_day_itself_is_not_visible(db):
    assert await val(db, date(2023, 5, 1)) is None
    assert await val(db, date(2023, 5, 2)) == 100


async def test_ytd_durations_are_not_quarters(db):
    f = await latest(db, CIK, REV, date(2023, 9, 1), duration=Q)
    assert (f.period_end, int(f.value)) == (date(2023, 6, 30), 110)


async def test_concept_fallback_picks_up_tag_change(db):
    assert await val(db, date(2023, 11, 2)) == 120


async def test_history_reflects_restatements_only_after_they_are_filed(db):
    before = await history(db, CIK, REV, date(2024, 4, 1), duration=Q)
    after = await history(db, CIK, REV, date(2024, 6, 1), duration=Q)
    assert [int(f.value) for f in before] == [120, 110, 100]
    assert [int(f.value) for f in after] == [120, 110, 90]


async def test_instant_facts(db):
    f = await latest(db, CIK, "Assets", date(2023, 6, 1), duration=Duration.INSTANT)
    assert f.value == Decimal("5000.5") and f.period_start is None


async def test_ingest_is_idempotent(db):
    again = await upsert_facts(db, parse_companyfacts(PAYLOAD) + [Q3])
    assert again == 0
    assert await db.fetchval("SELECT count(*) FROM facts") == 7


async def test_asof_query_uses_index(db):
    await db.execute("SET enable_seqscan = off")
    plan = await db.fetchval(
        "EXPLAIN SELECT * FROM facts WHERE cik = 1 AND concept = 'Revenues' AND filed < '2024-01-01'"
    )
    assert "facts_asof_idx" in plan or "facts_period_idx" in plan
