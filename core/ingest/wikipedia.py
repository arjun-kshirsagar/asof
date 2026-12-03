"""Company names for historical tickers, from Wikipedia (pinned revisions).

- "Historical components of the S&P 500": every index change with the added and
  removed ticker and the company name at the time.
- "List of S&P 500 companies": current members with their CIK.

Only facts (ticker, name, date, CIK) are extracted. Revisions are pinned so the
mapping is reproducible; bump them deliberately.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from html.parser import HTMLParser

import httpx

API = "https://en.wikipedia.org/w/api.php"
HISTORY_REVID = 1389622277   # Historical components of the S&P 500
CURRENT_REVID = 1384572480   # List of S&P 500 companies
USER_AGENT = "asof-research/0.1"


class _Tables(HTMLParser):
    """Top-level <table> cells as (text, rowspan, colspan). Footnote <sup> and <style> are dropped."""

    def __init__(self):
        super().__init__()
        self.tables: list[list[list[tuple[str, int, int]]]] = []
        self._depth = 0
        self._row = self._cell = None
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "table":
            self._depth += 1
            if self._depth == 1:
                self.tables.append([])
        elif self._depth == 1 and tag == "tr":
            self._row = []
        elif self._depth == 1 and tag in ("td", "th"):
            self._cell, self._span = [], (int(a.get("rowspan", 1)), int(a.get("colspan", 1)))
        elif tag in ("sup", "style"):
            self._skip += 1

    def handle_endtag(self, tag):
        if tag == "table":
            self._depth -= 1
        elif self._depth == 1 and tag in ("td", "th") and self._cell is not None:
            self._row.append((" ".join("".join(self._cell).split()), *self._span))
            self._cell = None
        elif self._depth == 1 and tag == "tr" and self._row is not None:
            self.tables[-1].append(self._row)
            self._row = None
        elif tag in ("sup", "style"):
            self._skip -= 1

    def handle_data(self, data):
        if self._cell is not None and not self._skip:
            self._cell.append(data)


def html_tables(html: str) -> list[list[list[str]]]:
    """Parse top-level tables into grids with rowspan/colspan expanded."""
    p = _Tables()
    p.feed(html)
    grids = []
    for table in p.tables:
        grid, carry = [], {}  # carry: col -> [text, rows_left]
        for row in table:
            out, cells, col = [], iter(row), 0
            while True:
                if col in carry:
                    out.append(carry[col][0])
                    carry[col][1] -= 1
                    if carry[col][1] == 0:
                        del carry[col]
                    col += 1
                    continue
                cell = next(cells, None)
                if cell is None:
                    break
                text, rs, cs = cell
                for _ in range(cs):
                    out.append(text)
                    if rs > 1:
                        carry[col] = [text, rs - 1]
                    col += 1
            grid.append(out)
        grids.append(grid)
    return grids


@dataclass(frozen=True)
class Change:
    effective: date
    ticker: str
    name: str
    side: str  # "added" | "removed"


def parse_changes(html: str) -> list[Change]:
    grid = next(g for g in html_tables(html) if g and g[0][:1] == ["Effective Date"])
    out = []
    for r in grid[2:]:  # two header rows
        if len(r) < 5:
            continue
        try:
            d = datetime.strptime(r[0], "%B %d, %Y").date()
        except ValueError:
            continue
        for side, (t, n) in (("added", r[1:3]), ("removed", r[3:5])):
            if t:
                out.append(Change(d, t.strip(), n.strip(), side))
    return out


def parse_current(html: str) -> dict[str, tuple[int, str]]:
    """TICKER -> (cik, name) for current members."""
    grid = next(g for g in html_tables(html) if g and g[0][:2] == ["Symbol", "Security"])
    cik_col = grid[0].index("CIK")
    return {r[0]: (int(r[cik_col]), r[1]) for r in grid[1:] if len(r) > cik_col and r[cik_col].isdigit()}


async def fetch_revision(http: httpx.AsyncClient, revid: int) -> str:
    r = await http.get(
        API,
        params={"action": "parse", "oldid": revid, "prop": "text", "format": "json", "formatversion": 2},
        headers={"User-Agent": USER_AGENT},
    )
    r.raise_for_status()
    return r.json()["parse"]["text"]
