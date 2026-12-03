import json
from datetime import date
from decimal import Decimal
from pathlib import Path

from core.ingest.edgar import parse_companyfacts

PAYLOAD = json.loads((Path(__file__).parent / "fixtures/companyfacts_small.json").read_text())


def test_parses_durations_instants_and_skips_null_values():
    rows = parse_companyfacts(PAYLOAD)
    assert len(rows) == 6  # 4 revenue (null dropped) + 1 assets + 1 dei; ifrs ignored
    assert {r.cik for r in rows} == {1234}

    assets = next(r for r in rows if r.concept == "Assets")
    assert assets.period_start is None
    assert assets.value == Decimal("5000.5")

    restated = [r for r in rows if r.concept == "Revenues" and r.period_end == date(2023, 3, 31)]
    assert sorted((r.filed, r.value) for r in restated) == [
        (date(2023, 5, 1), Decimal(100)),
        (date(2024, 5, 1), Decimal(90)),
    ]


def test_taxonomy_filter():
    rows = parse_companyfacts(PAYLOAD, taxonomies=("ifrs-full",))
    assert [r.concept for r in rows] == ["Revenue"]
