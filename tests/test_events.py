from datetime import date, datetime, timedelta, timezone

from core.events import events_as_of, visible_session
from core.ingest.filing_text import html_to_text, parse_full_submission

UTC = timezone.utc
CAL = [date(2024, 1, 1) + timedelta(days=i) for i in range(400) if (date(2024, 1, 1) + timedelta(days=i)).weekday() < 5]


def test_visibility_relative_to_the_open():
    # Thu 2024-02-01. EST: 09:30 ET = 14:30 UTC.
    assert visible_session(datetime(2024, 2, 1, 14, 0, tzinfo=UTC), date(2024, 2, 1), CAL) == date(2024, 2, 1)   # 09:00 ET
    assert visible_session(datetime(2024, 2, 1, 14, 30, tzinfo=UTC), date(2024, 2, 1), CAL) == date(2024, 2, 2)  # 09:30 ET exactly
    assert visible_session(datetime(2024, 2, 1, 21, 30, tzinfo=UTC), date(2024, 2, 1), CAL) == date(2024, 2, 2)  # 16:30 ET, after close


def test_visibility_dst_and_weekends():
    # Thu 2024-05-02 is EDT: 09:30 ET = 13:30 UTC. 13:15 UTC is before the open.
    assert visible_session(datetime(2024, 5, 2, 13, 15, tzinfo=UTC), date(2024, 5, 2), CAL) == date(2024, 5, 2)
    # Friday evening -> Monday.
    assert visible_session(datetime(2024, 5, 3, 21, 0, tzinfo=UTC), date(2024, 5, 3), CAL) == date(2024, 5, 6)
    # Saturday filing -> Monday.
    assert visible_session(datetime(2024, 5, 4, 15, 0, tzinfo=UTC), date(2024, 5, 4), CAL) == date(2024, 5, 6)
    # 01:00 UTC Friday is still Thursday evening in New York -> visible Friday.
    assert visible_session(datetime(2024, 5, 3, 1, 0, tzinfo=UTC), date(2024, 5, 2), CAL) == date(2024, 5, 3)


def test_no_acceptance_time_falls_back_to_next_session():
    assert visible_session(None, date(2024, 2, 1), CAL) == date(2024, 2, 2)


RAW = """<SEC-DOCUMENT>
<DOCUMENT>
<TYPE>8-K
<SEQUENCE>1
<FILENAME>k.htm
<TEXT>
<html><head><style>x{}</style></head><body><p>Item&nbsp;2.02 Results of Operations</p><p>See Exhibit 99.1.</p></body></html>
</TEXT>
</DOCUMENT>
<DOCUMENT>
<TYPE>EX-99.1
<SEQUENCE>2
<FILENAME>pr.htm
<TEXT>
<div>Revenue grew <b>12%</b>.</div><table><tr><td>Q1</td><td>$100</td></tr></table>
</TEXT>
</DOCUMENT>
<DOCUMENT>
<TYPE>GRAPHIC
<TEXT>begin 644 logo.jpg
</TEXT>
</DOCUMENT>
</SEC-DOCUMENT>"""


def test_parse_full_submission_keeps_body_and_ex99():
    docs = parse_full_submission(RAW)
    assert [(d.doc_type, d.filename) for d in docs] == [("8-K", "k.htm"), ("EX-99.1", "pr.htm")]
    assert docs[0].text == "Item 2.02 Results of Operations\n\nSee Exhibit 99.1."
    assert "Revenue grew 12%." in docs[1].text and "Q1 | $100" in docs[1].text


def test_html_to_text_plain_passthrough():
    assert html_to_text("  plain\n\n\n text ") == "plain\n\ntext"
    assert html_to_text("<table><tr><td></td><td> </td></tr></table><p>x</p>") == "x"


async def test_events_as_of_respects_acceptance_time_and_members(conn):
    await conn.execute(
        """INSERT INTO ticker_cik (ticker, start_date, end_date, membership_start, cik, status) VALUES
           ('AAPL', '2010-01-01', NULL, '2010-01-01', 320193, 'ok'),
           ('OLD', '2010-01-01', '2024-01-15', '2010-01-01', 999, 'ok')""")
    await conn.executemany(
        "INSERT INTO filings (cik, accn, form, filed, accepted_at, items) VALUES ($1,$2,$3,$4,$5,$6)",
        [
            (320193, "a-earn", "8-K", date(2024, 2, 1), datetime(2024, 2, 1, 21, 30, tzinfo=UTC), "2.02,9.01"),
            (320193, "a-exec", "8-K", date(2024, 1, 20), datetime(2024, 1, 20, 12, 0, tzinfo=UTC), "5.02"),
            (320193, "a-10q", "10-Q", date(2024, 2, 1), datetime(2024, 2, 1, 21, 0, tzinfo=UTC), None),
            (999, "old-late", "8-K", date(2024, 1, 20), datetime(2024, 1, 20, 12, 0, tzinfo=UTC), "2.02"),
        ],
    )
    # Session of Feb 1: the earnings 8-K (after the close) isn't visible yet.
    assert [e.accn for e in await events_as_of(conn, date(2024, 2, 1))] == ["a-exec"]
    feb2 = await events_as_of(conn, date(2024, 2, 2))
    assert [e.accn for e in feb2] == ["a-exec", "a-earn"]
    assert feb2[1].items == ("2.02", "9.01") and feb2[1].ticker == "AAPL"
    # Item filter; and OLD's filing after it left the index isn't attributed to anyone.
    assert [e.accn for e in await events_as_of(conn, date(2024, 2, 2), items=["2.02"])] == ["a-earn"]
