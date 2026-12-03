from datetime import date

from core.universe import Interval, parse_snapshots, replace_membership, snapshots_to_intervals, universe_as_of

# Mirrors real events: FB renamed to META on 2022-06-09; SIVB removed 2023-03-15;
# XYZ leaves and re-joins.
CSV = '''date,tickers
2022-01-03,"AAPL,FB,SIVB,XYZ"
2022-06-09,"AAPL,META,SIVB"
2023-03-15,"AAPL,META,XYZ"
'''


def test_intervals_handle_rename_removal_and_rejoin():
    iv = snapshots_to_intervals(parse_snapshots(CSV))
    assert iv == [
        Interval("AAPL", date(2022, 1, 3), None),
        Interval("FB", date(2022, 1, 3), date(2022, 6, 9)),
        Interval("META", date(2022, 6, 9), None),
        Interval("SIVB", date(2022, 1, 3), date(2023, 3, 15)),
        Interval("XYZ", date(2022, 1, 3), date(2022, 6, 9)),
        Interval("XYZ", date(2023, 3, 15), None),
    ]


async def test_universe_as_of_addition_and_removal(conn):
    iv = snapshots_to_intervals(parse_snapshots(CSV))
    await replace_membership(conn, "sp500", iv, "test")
    assert await universe_as_of(conn, date(2022, 6, 8)) == ["AAPL", "FB", "SIVB", "XYZ"]
    assert await universe_as_of(conn, date(2022, 6, 9)) == ["AAPL", "META", "SIVB"]  # addition effective same day
    assert await universe_as_of(conn, date(2023, 3, 14)) == ["AAPL", "META", "SIVB"]
    assert await universe_as_of(conn, date(2023, 3, 15)) == ["AAPL", "META", "XYZ"]  # removal effective same day


async def test_replace_is_idempotent(conn):
    iv = snapshots_to_intervals(parse_snapshots(CSV))
    await replace_membership(conn, "sp500", iv, "test")
    await replace_membership(conn, "sp500", iv, "test")
    assert await conn.fetchval("SELECT count(*) FROM index_membership") == len(iv)
