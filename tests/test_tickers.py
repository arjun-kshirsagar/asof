from datetime import date, datetime, timezone

from core.ingest.cik_lookup import NameIndex, parse_lookup
from core.names import names_match
from core.ingest.submissions import Company, Filing, parse_submissions, upsert_filings
from core.ingest.wikipedia import html_tables, parse_changes, parse_current
from core.tickers import (
    Candidate, Interval, NameOracle, cik_for, decide, filing_coverage, load_overrides, rename_successors,
)


def quarterly(start: date, end: date, cik=1):
    out, y, q = [], start.year, 0
    d = start
    while d <= end:
        out.append(Filing(cik, f"a-{d}", "10-Q", d, None, None, None, None))
        d = date(d.year + (d.month + 3 > 12), (d.month + 2) % 12 + 1, 15)
    return out


def company(cik, name, start, end, former=()):
    # former: names, or (name, from, to) tuples with ISO dates
    fn = [{"name": f} if isinstance(f, str) else {"name": f[0], "from": f[1], "to": f[2]} for f in former]
    return Company(cik, name, None, [], fn, quarterly(start, end, cik))


# ---- name matching ----

def test_names_match_ignores_suffixes_and_case():
    assert names_match({"Abiomed"}, ["ABIOMED INC"]) is True
    assert names_match({"Lowe's"}, ["LOWES COMPANIES INC"]) is True
    assert names_match({"VF Corporation"}, ["V F CORP"]) is True
    assert names_match({"IBM"}, ["INTERNATIONAL BUSINESS MACHINES CORP"]) is True
    assert names_match({"GE Aerospace"}, ["GENERAL ELECTRIC CO"]) is True
    assert names_match({"CR Bard"}, ["BARD C R INC /NJ/"]) is True
    assert names_match({"Amazon"}, ["AMAZON COM INC"]) is True
    assert names_match({"Estée Lauder Companies (The)"}, ["ESTEE LAUDER COMPANIES INC"]) is True
    assert names_match({"Meta Platforms"}, ["Meta Platforms, Inc."]) is True
    assert names_match({"Alexion Pharmaceuticals"}, ["Boston Scientific Corp"]) is False
    assert names_match(set(), ["anything"]) is None


# ---- coverage ----

def test_coverage_full_partial_none():
    f = [x.filed for x in quarterly(date(2014, 1, 15), date(2020, 12, 31))]
    assert filing_coverage(f, date(2015, 1, 1), date(2020, 6, 1)) == 1.0
    assert 0.3 < filing_coverage(f, date(2015, 1, 1), date(2025, 1, 1)) < 0.7
    assert filing_coverage(f, date(2023, 1, 1), None) == 0.0


# ---- decisions ----

def test_reused_ticker_prefers_company_that_filed_during_interval():
    iv = Interval("ABC", date(2015, 1, 1), date(2018, 1, 1))
    old = company(10, "AmerisourceBergen Corp", date(2014, 1, 15), date(2023, 1, 1))
    new = company(20, "Some New Co", date(2021, 1, 15), date(2026, 1, 1))
    d = decide(iv, [Candidate(20, "sec_current"), Candidate(10, "name_lookup")], {10: old, 20: new}, {"AmerisourceBergen"})
    assert (d.cik, d.status, d.method) == (10, "ok", "name_lookup")


def test_name_mismatch_is_flagged_not_hidden():
    iv = Interval("XYZ", date(2015, 1, 1), None)
    co = company(5, "Totally Different Inc", date(2014, 6, 1), date(2026, 1, 1))
    d = decide(iv, [Candidate(5, "sec_current")], {5: co}, {"Xyz Widgets"})
    assert d.status == "name_mismatch" and d.cik == 5


def test_partial_and_unresolved():
    iv = Interval("P", date(2015, 1, 1), date(2025, 1, 1))
    co = company(7, "P Corp", date(2014, 1, 15), date(2018, 1, 1))
    assert decide(iv, [Candidate(7, "sec_current")], {7: co}, {"P Corp"}).status == "partial"
    assert decide(iv, [], {}, {"P Corp"}).status == "unresolved"


def test_rename_successor_only_when_no_index_change_that_day():
    fb = Interval("FB", date(2013, 12, 23), date(2022, 6, 9))
    meta = Interval("META", date(2022, 6, 9), None)
    gone = Interval("OLD", date(2010, 1, 1), date(2022, 6, 9))
    changes = {date(2022, 6, 9): {"added": set(), "removed": {"OLD"}}}
    assert rename_successors([fb, meta, gone], changes) == {fb: [meta]}


# ---- parsers ----

WIKI = """
<table><tr><th>Effective Date</th><th colspan="2">Added</th><th colspan="2">Removed</th><th>Reason</th></tr>
<tr><th>Ticker</th><th>Security</th><th>Ticker</th><th>Security</th></tr>
<tr><td rowspan="2">March 18, 2024</td><td>SMCI</td><td>Supermicro</td><td>WHR</td><td>Whirlpool<sup>[1]</sup></td><td>cap</td></tr>
<tr><td>DECK</td><td>Deckers Brands</td><td>ZION</td><td>Zions Bancorporation</td><td>cap</td></tr>
</table>
<table><tr><th>Symbol</th><th>Security</th><th>CIK</th></tr><tr><td>MMM</td><td>3M</td><td>0000066740</td></tr></table>
"""


def test_wikipedia_rowspans_and_footnotes():
    grid = html_tables(WIKI)[0]
    assert grid[3][:3] == ["March 18, 2024", "DECK", "Deckers Brands"]
    ch = parse_changes(WIKI)
    assert [(c.ticker, c.side, c.name) for c in ch] == [
        ("SMCI", "added", "Supermicro"), ("WHR", "removed", "Whirlpool"),
        ("DECK", "added", "Deckers Brands"), ("ZION", "removed", "Zions Bancorporation"),
    ]
    assert all(c.effective == date(2024, 3, 18) for c in ch)
    assert parse_current(WIKI) == {"MMM": (66740, "3M")}


def test_name_lookup_from_sec_list():
    idx = NameIndex(parse_lookup("HOLOGIC INC:0000859737:\nHOLOGIC LIMITED PARTNERSHIP:0001566252:\n"
                                 "BARD C R INC /NJ/:0000009892:\nSIGMA ALDRICH CORP:0000090185:\n:0000000001:\n"))
    assert idx.lookup("Hologic")[0][0] == 859737  # Hologic Inc ranks above "Hologic LP"
    assert [c for c, _ in idx.lookup("CR Bard")] == [9892]
    assert [c for c, _ in idx.lookup("Sigma-Aldrich")] == [90185]


def test_parse_submissions():
    payload = {
        "cik": "0000001800", "name": "ABBOTT LABORATORIES", "sic": "2834", "tickers": ["ABT"],
        "formerNames": [{"name": "OLD ABBOTT", "from": "2001-01-01T00:00:00.000Z", "to": "2005-01-01T00:00:00.000Z"}],
        "filings": {
            "recent": {
                "accessionNumber": ["0001-24-1", "0001-24-2"], "form": ["10-Q", "8-K"],
                "filingDate": ["2024-05-01", "2024-04-17"], "acceptanceDateTime": ["2024-05-01T16:05:00.000Z", ""],
                "reportDate": ["2024-03-31", ""], "items": ["", "2.02,9.01"], "primaryDocument": ["q.htm", "k.htm"],
            },
            "files": [{"name": "CIK0000001800-submissions-001.json", "filingFrom": "2001-01-01", "filingTo": "2012-01-01"}],
        },
    }
    c, pages = parse_submissions(payload)
    assert c.cik == 1800 and c.tickers == ["ABT"] and c.former_names[0] == {"name": "OLD ABBOTT", "from": "2001-01-01", "to": "2005-01-01"}
    q, k = c.filings
    assert q.accepted_at == datetime(2024, 5, 1, 16, 5, tzinfo=timezone.utc) and q.report_date == date(2024, 3, 31)
    assert k.items == "2.02,9.01" and k.accepted_at is None and k.report_date is None
    assert pages[0]["filingTo"] == "2012-01-01"


# ---- db ----

async def test_filings_upsert_idempotent_and_cik_for(conn):
    f = quarterly(date(2020, 1, 15), date(2021, 1, 1))
    assert await upsert_filings(conn, f) == len(f)
    assert await upsert_filings(conn, f) == 0
    await conn.execute(
        """INSERT INTO ticker_cik (ticker, start_date, end_date, membership_start, cik, status) VALUES
           ('FB', '2013-12-23', '2022-06-09', '2013-12-23', 1326801, 'ok'),
           ('META', '2022-06-09', NULL, '2022-06-09', 1326801, 'ok')"""
    )
    assert await cik_for(conn, "FB", date(2022, 6, 8)) == (1326801, "ok")
    assert await cik_for(conn, "FB", date(2022, 6, 9)) is None
    assert await cik_for(conn, "META", date(2025, 1, 1)) == (1326801, "ok")


def test_entity_change_under_same_ticker_is_segmented():
    # Disney-style: old holdco files until early 2019, new holdco from then on.
    iv = Interval("DIS", date(1996, 1, 2), None)
    old = company(1001039, "WALT DISNEY CO/", date(2014, 1, 15), date(2019, 2, 1))
    new = company(1744489, "Walt Disney Co", date(2019, 4, 15), date(2026, 1, 1))
    d = decide(iv, [Candidate(1744489, "wiki_current"), Candidate(1001039, "name_lookup")],
               {1001039: old, 1744489: new}, {"The Walt Disney Company"})
    assert d.status == "ok" and d.method == "segmented"
    assert d.segments == [(date(1996, 1, 2), date(2019, 4, 15), 1001039), (date(2019, 4, 15), None, 1744489)]
    assert d.cik == 1744489


def test_segments_need_matching_names():
    iv = Interval("X", date(2015, 1, 1), None)
    a = company(1, "Xylo Corp", date(2014, 1, 15), date(2019, 2, 1))
    b = company(2, "Unrelated Inc", date(2019, 4, 15), date(2026, 1, 1))
    d = decide(iv, [Candidate(1, "sec_current"), Candidate(2, "name_lookup")], {1: a, 2: b}, {"Xylo"})
    assert d.status == "partial" and d.cik == 1


def test_overrides_allow_blank_cik(tmp_path):
    p = tmp_path / "o.csv"
    p.write_text("# c\nticker,start_date,cik,note\nFRC,2019-01-02,,FDIC filer\nX,2020-01-01,123,checked\n")
    assert load_overrides(p) == {("FRC", date(2019, 1, 2)): (None, "FDIC filer"), ("X", date(2020, 1, 1)): (123, "checked")}


def test_name_alike_company_cannot_take_over_without_filings():
    # "WestRock" name-matches "Westrock Coffee Co"; filing history must decide.
    iv = Interval("WRK", date(2015, 7, 2), date(2024, 7, 8))
    real = company(1, "WestRock Co", date(2015, 4, 15), date(2024, 6, 1))
    coffee = company(2, "Westrock Coffee Co", date(2022, 9, 15), date(2026, 1, 1))
    d = decide(iv, [Candidate(2, "name_lookup"), Candidate(1, "name_lookup")], {1: real, 2: coffee}, {"WestRock"})
    assert (d.status, d.segments) == ("ok", [(iv.start, iv.end, 1)])


def test_lookup_prefers_companies_over_people():
    idx = NameIndex(parse_lookup("HARMAN JOHN:0000000005:\nHARMAN INTERNATIONAL INDUSTRIES INC /DE/:0000800459:\n"))
    assert [c for c, _ in idx.lookup("Harman International", limit=1)] == [800459]


def test_strong_evidence_beats_loose_name_lookup():
    # APA: Clearfield (formerly "APA Optics") name-matches and filed throughout, but the
    # current-ticker entity plus the curated predecessor cover the interval.
    iv = Interval("APA", date(1997, 7, 28), None)
    apache = company(6769, "APACHE CORP", date(2014, 1, 15), date(2021, 3, 1))
    apa = company(1841666, "APA Corp", date(2021, 4, 15), date(2026, 1, 1))
    clearfield = company(796505, "Clearfield, Inc.", date(2014, 1, 15), date(2026, 1, 1), former=["APA OPTICS INC"])
    d = decide(iv, [Candidate(1841666, "sec_current"), Candidate(6769, "name_hint"), Candidate(796505, "name_lookup")],
               {6769: apache, 1841666: apa, 796505: clearfield}, {"APA Corporation", "Apache Corp"})
    assert d.status == "ok" and [c for _, _, c in d.segments] == [6769, 1841666]


def test_full_name_breaks_ties():
    iv = Interval("HAR", date(2006, 2, 1), date(2017, 3, 13))
    handy = company(106618, "HANDY & HARMAN LTD.", date(2005, 1, 15), date(2018, 1, 1))
    harman = company(800459, "HARMAN INTERNATIONAL INDUSTRIES INC /DE/", date(2005, 1, 15), date(2017, 3, 1))
    d = decide(iv, [Candidate(106618, "name_lookup"), Candidate(800459, "name_lookup")],
               {106618: handy, 800459: harman}, {"Harman International"})
    assert (d.status, d.cik) == ("ok", 800459)


def test_no_index_name_is_unverified_not_ok():
    iv = Interval("BBT", date(1996, 1, 2), date(2019, 12, 9))
    reused = company(1, "Beacon Financial Corp", date(2014, 1, 15), date(2026, 1, 1))
    assert decide(iv, [Candidate(1, "sec_current")], {1: reused}, set()).status == "unverified"


def test_reverse_merger_uses_names_at_the_time():
    # JCI: Tyco's entity took the Johnson Controls name in Sept 2016. Before that, the JCI
    # ticker meant Johnson Controls Inc, a different CIK.
    iv = Interval("JCI", date(1996, 1, 2), None)
    tyco = company(833444, "Johnson Controls International plc", date(2014, 1, 15), date(2026, 1, 1),
                   former=[("TYCO INTERNATIONAL plc", "2014-11-17", "2016-09-07")])
    jci_old = company(53669, "JOHNSON CONTROLS INC", date(2014, 1, 15), date(2016, 8, 1))
    oracle = NameOracle({"JCI": {"Johnson Controls International"}, "TYC": {"Tyco International"}})
    d = decide(iv, [Candidate(833444, "wiki_current"), Candidate(53669, "name_lookup")],
               {833444: tyco, 53669: jci_old}, {"Johnson Controls International"}, oracle)
    assert d.status == "ok" and [c for _, _, c in d.segments] == [53669, 833444]
    assert date(2016, 6, 1) < d.segments[1][0] < date(2017, 1, 1)  # merger closed 2016-09-02; 90-day name lag


def test_dash_and_accent_normalisation():
    assert names_match({"Brown\u2013Forman"}, ["BROWN FORMAN CORP"]) is True


def test_plain_rename_keeps_one_entity():
    # Wal-Mart Stores -> Walmart: the old name belongs to no other index member.
    iv = Interval("WMT", date(1996, 1, 2), None)
    wmt = company(104169, "Walmart Inc.", date(2014, 1, 15), date(2026, 1, 1),
                  former=[("WAL MART STORES INC", "1994-01-01", "2018-02-01")])
    oracle = NameOracle({"WMT": {"Walmart"}, "TGT": {"Target"}})
    d = decide(iv, [Candidate(104169, "wiki_current")], {104169: wmt}, {"Walmart"}, oracle)
    assert (d.status, d.segments) == ("ok", [(iv.start, None, 104169)])
