from datetime import date, timedelta
from decimal import Decimal

from core.ingest.universe_prices import Choice, Member, assess, choose_symbol
from core.prices import Bar


def m(ticker, current=(), ciks=(1,), last_filing=None, start=date(2015, 1, 1), end=None):
    return Member(ticker, start, end, ciks, current, last_filing)


def bars(start, end):
    out, d = [], start
    while d <= end:
        if d.weekday() < 5:
            out.append(Bar(d, None, None, None, Decimal(1), Decimal(1), 1))
        d += timedelta(days=1)
    return out


CAL = [b.date for b in bars(date(2014, 1, 1), date(2025, 12, 31))]


def test_symbol_choice():
    assert choose_symbol(m("AAPL", ("AAPL",))) == Choice("AAPL", "current_ticker")
    assert choose_symbol(m("BRK.B", ("BRK-A", "BRK-B"))) == Choice("BRK-B", "current_ticker")
    # Renamed: never the old ticker, which may belong to someone else now.
    assert choose_symbol(m("FB", ("META",))) == Choice("META", "company_current_ticker")
    assert choose_symbol(m("ABMD", ())) == Choice("ABMD", "historical_ticker")


def test_delisted_company_with_live_series_is_a_reused_ticker():
    mem = m("XYZ", (), last_filing=date(2018, 5, 1), end=date(2018, 3, 1))
    status, cov, note = assess(mem, Choice("XYZ", "historical_ticker"), bars(date(2014, 1, 1), date(2025, 12, 31)), CAL)
    assert status == "rejected_reused" and "reused" in note


def test_delisted_company_series_that_stops_is_kept():
    mem = m("XYZ", (), last_filing=date(2018, 5, 1), start=date(2015, 1, 1), end=date(2018, 3, 1))
    status, cov, _ = assess(mem, Choice("XYZ", "historical_ticker"), bars(date(2014, 1, 1), date(2018, 3, 5)), CAL)
    assert status == "ok" and cov == 1.0


def test_partial_missing_and_segment_flag():
    mem = m("ABC", ("ABC",), ciks=(1, 2))
    status, cov, note = assess(mem, Choice("ABC", "current_ticker"), bars(date(2020, 1, 1), date(2025, 12, 31)), CAL)
    assert status == "partial" and 0.4 < cov < 0.6 and note.startswith("segmented")
    assert assess(mem, Choice("ABC", "current_ticker"), [], CAL)[0] == "missing"


def test_series_starting_after_interval_is_another_security():
    mem = m("DOW", (), last_filing=date(2025, 11, 1), start=date(1996, 1, 2), end=date(2017, 9, 1))
    status, _, note = assess(mem, Choice("DOW", "historical_ticker"), bars(date(2019, 3, 20), date(2025, 12, 31)), CAL)
    assert status == "rejected_reused" and "different security" in note
