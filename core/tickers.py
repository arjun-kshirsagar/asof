"""Ticker -> CIK over time, for every index-membership interval.

A ticker is not a company. Tickers get renamed (FB -> META), reused by unrelated
companies, and vanish when a company is acquired; a company's legal entity (and
CIK) can also change under the same ticker (Disney 2019, Cigna 2018, Broadcom 2018).

For each membership interval we collect candidate CIKs and trust them only if
  1. they filed periodic reports (10-K/10-Q) throughout the interval, alone or as a
     sequence of entities (segments), and
  2. their EDGAR name (current or former) matches a name the index used for the
     ticker, when we know one.

Candidates come from: manual overrides, Wikipedia's current-member CIKs, SEC's
current ticker map, SEC's full name list (looked up with names from Wikipedia's
change history and data/ticker_name_hints.csv), and rename chains (a ticker that
ends on the day another starts, with no index change recorded that day).

    python -m core.tickers            # resolve, write ticker_cik + data/coverage/ticker_cik.csv
"""
from __future__ import annotations

import asyncio
import bisect
import csv
import json
import logging
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

import asyncpg
import httpx

from core.db import apply_schema, create_pool
from core.ingest.cik_lookup import NameIndex, load_index
from core.ingest.edgar import EdgarClient
from core.ingest.submissions import PERIODIC_FORMS, Company, fetch_company, upsert_company_meta, upsert_filings
from core.ingest.wikipedia import CURRENT_REVID, HISTORY_REVID, fetch_revision, parse_changes, parse_current
from core.names import full_similarity, names_match, similarity

log = logging.getLogger("asof.tickers")

ROOT = Path(__file__).resolve().parents[1]
OVERRIDES = ROOT / "data" / "cik_overrides.csv"
NAME_HINTS = ROOT / "data" / "ticker_name_hints.csv"
COVERAGE_CSV = ROOT / "data" / "coverage" / "ticker_cik.csv"
CACHE_DIR = ROOT / "data" / "raw" / "http_cache"
LOOKUP_CACHE = ROOT / "data" / "raw" / "cik-lookup-data.txt"
WINDOW = (date(2015, 1, 1), date(2025, 12, 31))
FILINGS_SINCE = date(2013, 1, 1)
TOL = timedelta(days=120)


# ---------- pure logic ----------

def _checkpoints(start: date, end: date | None, window=WINDOW) -> list[date]:
    lo, hi = max(start, window[0]), min(end or window[1], window[1])
    if hi < lo:
        return []
    out, t = [], lo
    while t <= hi:
        out.append(t)
        t += timedelta(days=91)
    if out[-1] != hi:
        out.append(hi)
    return out


def _near(ds: list[date], c: date) -> bool:
    i = bisect.bisect_left(ds, c - TOL)
    return i < len(ds) and ds[i] <= c + TOL


def covers(cov: float, iv: Interval) -> bool:
    """Good enough to trust: at most one missed quarterly checkpoint, or 5% on very long
    intervals. A percentage alone would let a year of the wrong entity through on a
    30-quarter interval."""
    n = len(_checkpoints(iv.start, iv.end)) or 1
    missed = round((1 - cov) * n)
    return missed <= max(1, int(0.05 * n))


def filing_coverage(dates: list[date], start: date, end: date | None, window=WINDOW) -> float:
    """Share of quarterly checkpoints in the interval (clipped to the window) with a periodic
    filing within 120 days. 1.0 means the company was filing throughout."""
    checks = _checkpoints(start, end, window)
    if not checks:
        return 1.0
    ds = sorted(dates)
    return sum(_near(ds, c) for c in checks) / len(checks)


@dataclass(frozen=True)
class Interval:
    ticker: str
    start: date
    end: date | None


@dataclass
class Candidate:
    cik: int
    method: str


@dataclass
class Decision:
    status: str
    method: str | None
    segments: list[tuple[date, date | None, int | None]]  # (start, end, cik), covering the interval
    evidence: dict = field(default_factory=dict)

    @property
    def cik(self) -> int | None:
        """The CIK at the end of the interval (the current entity for live members)."""
        return self.segments[-1][2] if self.segments else None


METHOD_RANK = {"override": 0, "wiki_current": 1, "sec_current": 2, "rename_chain": 3, "name_lookup": 4, "name_hint": 5}


def _periodic(co: Company) -> list[date]:
    return sorted(f.filed for f in co.filings if f.form in PERIODIC_FORMS)


NAME_LAG = timedelta(days=90)


def names_at(co: Company, d: date) -> list[str]:
    """EDGAR names the entity used within NAME_LAG of date `d`. Needed because of reverse
    mergers: CIK 833444 is "Johnson Controls International" today but was Tyco until 2016
    (and ADT Ltd before 1997), so a name match only counts for the right period."""
    out: list[str] = []
    last_to: date | None = None
    for f in co.former_names:
        lo = date.fromisoformat(f["from"]) if f.get("from") else None
        hi = date.fromisoformat(f["to"]) if f.get("to") else None
        if hi and (last_to is None or hi > last_to):
            last_to = hi
        if f.get("name") and (lo is None or lo - NAME_LAG <= d) and (hi is None or d <= hi + NAME_LAG):
            out.append(f["name"])
    if last_to is None or d >= last_to - NAME_LAG:
        out.append(co.name)
    return out


class NameOracle:
    """Which index tickers a company name belongs to, across all tickers we have names for.

    Plain renames (Wal-Mart Stores -> Walmart, Kellogg -> Kellanova) are fine: the old
    name belongs to no other index member. Reverse mergers are not: CIK 833444 was named
    Tyco until 2016, and Tyco was its own index member, so that period isn't JCI's."""

    def __init__(self, names_by_ticker: dict[str, set[str]]):
        self._names = {t: ns for t, ns in names_by_ticker.items() if ns}
        self._cache: dict[str, frozenset[str]] = {}

    def tickers_for(self, name: str) -> frozenset[str]:
        if name not in self._cache:
            self._cache[name] = frozenset(
                t for t, ns in self._names.items() if any(similarity(n, name) > 0.5 for n in ns)
            )
        return self._cache[name]

    def belongs_elsewhere(self, edgar_names: list[str], own_names: set[str]) -> bool:
        """True if these names identify a different index company than `own_names`."""
        for n in edgar_names:
            for t in self.tickers_for(n):
                if not names_match(own_names, list(self._names[t])):
                    return True
        return False


def pit_coverage(
    co: Company, dates: list[date], iv: Interval, index_names: set[str], oracle: NameOracle | None
) -> tuple[float, list[date]]:
    """Coverage counting only filings made while the entity was this company: its name at
    the time matches ours, or at least doesn't identify a different index company.
    Returns the coverage and the qualifying filing dates (used for segmenting)."""
    if not index_names or oracle is None:
        return filing_coverage(dates, iv.start, iv.end), dates
    ok_dates = []
    for d in dates:
        at = names_at(co, d)
        if names_match(index_names, at) or not oracle.belongs_elsewhere(at, index_names):
            ok_dates.append(d)
    return filing_coverage(ok_dates, iv.start, iv.end), ok_dates


# Strong evidence ties a CIK to this ticker directly (or via a curated name); weak
# evidence is a loose name lookup. Weak candidates are only considered when the strong
# ones can't cover the interval: "APA Corporation" name-matches Clearfield Inc (formerly
# "APA Optics"), which also filed throughout.
STRONG = {"override", "wiki_current", "sec_current", "rename_chain", "name_hint"}
STATUS_RANK = {"ok": 0, "unverified": 1, "name_mismatch": 2, "partial": 3, "unresolved": 4}


def decide(
    iv: Interval, candidates: list[Candidate], companies: dict[int, Company], index_names: set[str],
    oracle: NameOracle | None = None,
) -> Decision:
    strong = _decide(iv, [c for c in candidates if c.method in STRONG], companies, index_names, oracle)
    if strong.status == "ok":
        return strong
    full = _decide(iv, candidates, companies, index_names, oracle)
    return full if STATUS_RANK[full.status] < STATUS_RANK[strong.status] else strong


def _decide(
    iv: Interval, candidates: list[Candidate], companies: dict[int, Company], index_names: set[str],
    oracle: NameOracle | None,
) -> Decision:
    scored, seen = [], set()
    for c in sorted(candidates, key=lambda c: METHOD_RANK[c.method]):
        if c.cik in seen or c.cik not in companies:
            continue
        seen.add(c.cik)
        co = companies[c.cik]
        ds = _periodic(co)
        edgar_names = [co.name, *(f["name"] for f in co.former_names if f.get("name"))]
        nm = names_match(index_names, edgar_names)
        sim = max((full_similarity(a, b) for a in index_names for b in edgar_names), default=0.0)
        cov, ok_dates = pit_coverage(co, ds, iv, index_names, oracle) if nm else (filing_coverage(ds, iv.start, iv.end), ds)
        scored.append({"c": c, "co": co, "dates": ok_dates, "cov": cov, "name": nm, "sim": sim})
    base = {
        "index_names": sorted(index_names),
        "candidates": [{"cik": s["c"].cik, "method": s["c"].method, "edgar_name": s["co"].name,
                        "coverage": round(s["cov"], 3), "name_match": s["name"]} for s in scored],
    }
    if not scored:
        return Decision("unresolved", None, [(iv.start, iv.end, None)], base)

    def rank(s):
        ok = covers(s["cov"], iv)
        return (ok and s["name"] is True, ok and s["name"] is None, ok, s["name"] is True, s["sim"], s["cov"],
                -METHOD_RANK[s["c"].method])

    best = max(scored, key=rank)
    single = {**base, "coverage": round(best["cov"], 3), "name_match": best["name"], "edgar_name": best["co"].name}
    if covers(best["cov"], iv) and best["name"] is True:
        return Decision("ok", best["c"].method, [(iv.start, iv.end, best["c"].cik)], single)

    seg = _segment(iv, [s for s in scored if s["name"] is True and s["cov"] > 0])
    if seg is not None and covers(seg[1], iv):
        segments, cov = seg
        return Decision("ok", "segmented", segments, {**base, "coverage": round(cov, 3), "name_match": True,
                                                     "edgar_name": " -> ".join(companies[c].name for _, _, c in segments)})
    if covers(best["cov"], iv):
        # Filing history fits but the name doesn't (or there's no name to check): keep the
        # CIK so it can be reviewed, but don't call it ok.
        status = "unverified" if best["name"] is None else "name_mismatch"
        return Decision(status, best["c"].method, [(iv.start, iv.end, best["c"].cik)], single)
    if best["cov"] == 0:
        return Decision("unresolved", None, [(iv.start, iv.end, None)], base)
    return Decision("partial", best["c"].method, [(iv.start, iv.end, best["c"].cik)], single)


def _segment(iv: Interval, eligible: list[dict]) -> tuple[list[tuple[date, date | None, int]], float] | None:
    """Cover the interval with a sequence of entities. Walk the quarterly checkpoints: keep
    the current entity while it keeps filing, otherwise hand over to the eligible entity
    (best overall coverage first) that filed near this checkpoint. A hand-over takes effect
    on the new entity's first periodic filing after the previous checkpoint. Every segment
    therefore owns at least one checkpoint it actually filed for."""
    checks = _checkpoints(iv.start, iv.end)
    if len(eligible) < 2 or not checks:
        return None
    pool = sorted(eligible, key=lambda s: (-s["cov"], METHOD_RANK[s["c"].method]))
    owners: list[tuple[int, dict]] = []  # (checkpoint index where ownership starts, entity)
    covered = 0
    for k, c in enumerate(checks):
        cur = owners[-1][1] if owners else None
        if cur is not None and _near(cur["dates"], c):
            covered += 1
            continue
        nxt = next((s for s in pool if _near(s["dates"], c)), None)
        if nxt is None:
            continue
        covered += 1
        if nxt is not cur:
            owners.append((k, nxt))
    if len(owners) < 2:
        return None
    segments = []
    for i, (k, s) in enumerate(owners):
        if i == 0:
            start = iv.start
        else:
            prev_check = checks[k - 1] if k > 0 else checks[0]
            start = next(d for d in s["dates"] if d >= prev_check - TOL)
            start = max(start, segments[-1][0] + timedelta(days=1))
        segments.append([start, None, s["c"].cik])
    for i in range(len(segments) - 1):
        segments[i][1] = segments[i + 1][0]
    segments[-1][1] = iv.end
    return [tuple(x) for x in segments], covered / len(checks)


def rename_successors(intervals: list[Interval], changes_by_date: dict[date, dict[str, set[str]]]) -> dict[Interval, list[Interval]]:
    """Intervals that end on the day another starts, where the index recorded no change
    for either ticker that day: almost always a ticker rename (FB -> META)."""
    starts = defaultdict(list)
    for iv in intervals:
        starts[iv.start].append(iv)
    out = {}
    for iv in intervals:
        if iv.end is None:
            continue
        day = changes_by_date.get(iv.end, {"added": set(), "removed": set()})
        if iv.ticker in day["removed"]:
            continue
        succ = [s for s in starts.get(iv.end, []) if s.ticker != iv.ticker and s.ticker not in day["added"]]
        if succ:
            out[iv] = succ
    return out


def sec_ticker(t: str) -> str:
    return t.replace(".", "-")


def _read_csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open() as f:
        return list(csv.DictReader(line for line in f if line.strip() and not line.startswith("#")))


def load_overrides(path: Path = OVERRIDES) -> dict[tuple[str, date], tuple[int | None, str]]:
    """Blank cik = the company had no SEC filings for this interval (e.g. a bank filing with the FDIC)."""
    return {(r["ticker"], date.fromisoformat(r["start_date"])): (int(r["cik"]) if r["cik"].strip() else None, r["note"])
            for r in _read_csv(path)}


def load_name_hints(path: Path = NAME_HINTS) -> dict[str, set[str]]:
    out: dict[str, set[str]] = defaultdict(set)
    for r in _read_csv(path):
        out[r["ticker"]].add(r["name"])
    return out


# ---------- orchestration ----------

async def _fetch_all(client: EdgarClient, pool: asyncpg.Pool, ciks: dict[int, str], companies: dict[int, Company]) -> None:
    sem = asyncio.Semaphore(8)

    async def one(cik: int, ticker: str):
        async with sem:
            co = await fetch_company(client, cik, FILINGS_SINCE)
        if co is None:
            log.warning("no submissions for CIK %s (%s)", cik, ticker)
            return
        companies[cik] = co
        async with pool.acquire() as conn:
            await upsert_company_meta(conn, co, ticker)
            await upsert_filings(conn, co.filings)

    todo = {c: t for c, t in ciks.items() if c not in companies}
    if todo:
        log.info("fetching submissions for %d companies", len(todo))
    for r in await asyncio.gather(*(one(c, t) for c, t in todo.items()), return_exceptions=True):
        if isinstance(r, BaseException):
            log.error("submissions fetch failed: %r", r)


async def resolve(pool: asyncpg.Pool, client: EdgarClient) -> dict[Interval, Decision]:
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT ticker, start_date, end_date FROM index_membership
               WHERE index_name = 'sp500' AND start_date <= $2 AND (end_date IS NULL OR end_date > $1)""",
            *WINDOW,
        )
    intervals = [Interval(r["ticker"], r["start_date"], r["end_date"]) for r in rows]
    log.info("%d membership intervals overlap %s..%s", len(intervals), *WINDOW)

    async with httpx.AsyncClient(timeout=60) as http:
        changes = parse_changes(await fetch_revision(http, HISTORY_REVID))
        wiki_current = parse_current(await fetch_revision(http, CURRENT_REVID))
    names: dict[str, set[str]] = defaultdict(set)
    changes_by_date: dict[date, dict[str, set[str]]] = defaultdict(lambda: {"added": set(), "removed": set()})
    for ch in changes:
        names[ch.ticker].add(ch.name)
        changes_by_date[ch.effective][ch.side].add(ch.ticker)
    for t, (_, n) in wiki_current.items():
        names[t].add(n)
    hints = load_name_hints()
    for t, ns in hints.items():
        names[t] |= ns
    oracle = NameOracle(names)
    sec_map = await client.ticker_map()
    overrides = load_overrides()
    index: NameIndex = await load_index(client, LOOKUP_CACHE)

    # Phase A: direct candidates.
    cands: dict[Interval, list[Candidate]] = defaultdict(list)
    for iv in intervals:
        ov = overrides.get((iv.ticker, iv.start))
        if ov and ov[0] is not None:
            cands[iv].append(Candidate(ov[0], "override"))
        if iv.end is None and iv.ticker in wiki_current:
            cands[iv].append(Candidate(wiki_current[iv.ticker][0], "wiki_current"))
        if sec_ticker(iv.ticker) in sec_map:
            cands[iv].append(Candidate(sec_map[sec_ticker(iv.ticker)][0], "sec_current"))
    companies: dict[int, Company] = {}
    await _fetch_all(client, pool, {c.cik: iv.ticker for iv, cs in cands.items() for c in cs}, companies)
    decisions = {iv: decide(iv, cands[iv], companies, names[iv.ticker], oracle) for iv in intervals}

    # Phase B: name lookups for anything not yet ok. Also run for ok-but-short intervals?
    # No: a single entity filing throughout with a matching name is the strongest evidence we have.
    todo = [iv for iv in intervals if decisions[iv].status != "ok" and (iv.ticker, iv.start) not in overrides]
    log.info("phase B: %d intervals need name lookups / rename chains", len(todo))
    for iv in todo:
        for n in names.get(iv.ticker, ()):
            method = "name_hint" if n in hints.get(iv.ticker, ()) else "name_lookup"
            for cik, _ in index.lookup(n):
                cands[iv].append(Candidate(cik, method))
    await _fetch_all(client, pool, {c.cik: iv.ticker for iv in todo for c in cands[iv]}, companies)
    for iv in todo:
        decisions[iv] = decide(iv, cands[iv], companies, names[iv.ticker], oracle)

    # Rename chains, after everything else so successors are resolved. Two passes handle A -> B -> C.
    succ = rename_successors(intervals, changes_by_date)
    for _ in range(2):
        for iv, nexts in succ.items():
            if decisions[iv].status == "ok" or (iv.ticker, iv.start) in overrides:
                continue
            for s in nexts:
                for _, _, cik in decisions[s].segments:
                    if cik is not None and decisions[s].status == "ok":
                        cands[iv].append(Candidate(cik, "rename_chain"))
            nm = names[iv.ticker] | {n for s in nexts for n in names.get(s.ticker, ())}
            decisions[iv] = decide(iv, cands[iv], companies, nm, oracle)

    for iv in intervals:
        if (iv.ticker, iv.start) in overrides:
            cik, note = overrides[(iv.ticker, iv.start)]
            status = "override" if cik is not None else "no_sec_data"
            decisions[iv] = Decision(status, "override", [(iv.start, iv.end, cik)], decisions[iv].evidence | {"override_note": note})
    return decisions


async def write_results(pool: asyncpg.Pool, decisions: dict[Interval, Decision]) -> None:
    rows = [
        (iv.ticker, s, e, iv.start, cik, d.status, d.method, json.dumps(d.evidence))
        for iv, d in decisions.items() for (s, e, cik) in d.segments
    ]
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute("DELETE FROM ticker_cik")
        await conn.executemany(
            """INSERT INTO ticker_cik (ticker, start_date, end_date, membership_start, cik, status, method, evidence)
               VALUES ($1, $2, $3, $4, $5, $6, $7, $8::jsonb)""",
            rows,
        )
    COVERAGE_CSV.parent.mkdir(parents=True, exist_ok=True)
    with COVERAGE_CSV.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["ticker", "membership_start", "membership_end", "segments", "status", "method",
                    "coverage", "name_match", "edgar_name", "index_names"])
        for iv, d in sorted(decisions.items(), key=lambda x: (x[0].ticker, x[0].start)):
            e = d.evidence
            segs = "; ".join(f"{c or '-'}@{s}" for s, _, c in d.segments)
            w.writerow([iv.ticker, iv.start, iv.end or "", segs, d.status, d.method or "", e.get("coverage", ""),
                        e.get("name_match", ""), e.get("edgar_name", ""), "; ".join(e.get("index_names", []))])


async def cik_for(conn: asyncpg.Connection, ticker: str, d: date) -> tuple[int | None, str] | None:
    """The CIK a ticker referred to on date `d`, with its mapping status. None if the ticker
    wasn't an index member then."""
    r = await conn.fetchrow(
        """SELECT cik, status FROM ticker_cik
           WHERE ticker = $1 AND start_date <= $2 AND (end_date IS NULL OR end_date > $2)""",
        ticker, d,
    )
    return None if r is None else (r["cik"], r["status"])


async def main() -> None:
    from core.config import sec_user_agent

    pool = await create_pool(max_size=8)
    try:
        async with pool.acquire() as conn:
            await apply_schema(conn)
        async with EdgarClient(sec_user_agent(), cache_dir=CACHE_DIR) as client:
            decisions = await resolve(pool, client)
        await write_results(pool, decisions)
    finally:
        await pool.close()
    counts = defaultdict(int)
    for d in decisions.values():
        counts[d.status] += 1
    log.info("resolved %d intervals: %s -> %s", len(decisions), dict(counts), COVERAGE_CSV.relative_to(ROOT))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    asyncio.run(main())
