"""Experiment 3: LLM hindsight, masked vs unmasked labels. Plan: research/exp3_plan.md.

    uv run python research/exp3_hindsight.py sample     # draw the 200 filings, write sample.csv
    uv run python research/exp3_hindsight.py fetch      # fetch their text from EDGAR (SEC_USER_AGENT)
    uv run python research/exp3_hindsight.py label --provider codex   # both arms, resumable
    uv run python research/exp3_hindsight.py analyze

Committed outputs: sample.csv (metadata only), labels.csv (labels, quotes are short
excerpts), summary.json, report.md, chart. Filing text stays in Postgres.
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import json
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import asyncpg  # noqa: E402

from core.classifier import ALL  # noqa: E402
from core.db import database_url  # noqa: E402

OUT = ROOT / "research/results/exp3"
SAMPLE = OUT / "sample.csv"
SEED = 20261207
YEARS = range(2016, 2025)
N = 200
TOPIC = "the company's overall business momentum and outlook"
HORIZON = 21           # sessions after the entry session
SOURCE = "yfinance"
ARMS = ("unmasked", "masked")
SCORE = {"intact": 1, "at_risk": 0, "broken": -1}


# --- masking --------------------------------------------------------------------------------

_SUFFIX = re.compile(r"[,\s]+(inc|incorporated|corp|corporation|co|company|ltd|limited|plc|llc|lp|l\.p|"
                     r"holdings?|group|n\.v|s\.a|ag|se|the)\.?$", re.I)
_COMMON = {"general", "american", "united", "first", "international", "national", "southern", "northern",
           "western", "eastern", "public", "service", "energy", "financial", "capital", "health", "global",
           "new", "the", "republic", "consolidated", "pacific", "atlantic", "central", "digital", "best",
           "home", "data", "intercontinental", "applied", "advanced", "marathon", "texas", "las", "royal"}
_MONTHS = r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?"
_DATE_PATTERNS = [
    re.compile(rf"\b{_MONTHS}\s+\d{{1,2}},?\s+(?:19|20)\d{{2}}\b", re.I),
    re.compile(r"\b\d{1,2}/\d{1,2}/(?:19|20)?\d{2}\b"),
    re.compile(r"\b(?:19|20)\d{2}-\d{2}-\d{2}\b"),
]
_YEAR = re.compile(r"\b(?:19[89]\d|20[0-3]\d)\b")
_FY = re.compile(r"\b(FY|Q[1-4]\s?|fiscal\s)'?(\d{2})\b", re.I)
_APOS_YEAR = re.compile(r"(?<=\s)'\d{2}\b")


def name_variants(name: str | None) -> list[str]:
    """'JPMORGAN CHASE & CO' -> ['JPMORGAN CHASE & CO', 'JPMORGAN CHASE', 'JPMORGAN']."""
    if not name:
        return []
    name = re.sub(r"\s*/[A-Za-z]+/?\s*$", "", name.strip())   # SEC state tags: /DE/, /MN, /NEW/
    out, cur = {name}, name.rstrip(".")
    while True:
        nxt = _SUFFIX.sub("", cur).strip().rstrip(",&").strip()
        if nxt == cur or not nxt:
            break
        out.add(nxt)
        cur = nxt
    cur = re.sub(r"\s*&\s*$", "", cur)
    out.add(cur)
    first = cur.split()[0] if cur.split() else ""
    if len(first) >= 4 and first.lower() not in _COMMON:
        out.add(first)
    return sorted((v for v in out if len(v) >= 3), key=len, reverse=True)


def mask(text: str, names: list[str], tickers: list[str]) -> str:
    for n in names:
        text = re.sub(rf"\b{re.escape(n)}(?:'s|’s)?(?=\W|$)", "the Company", text, flags=re.I)
    for t in tickers:
        t = t.replace(".", r"\.")
        # Exchange-qualified always; bare ticker only when long enough not to be a word.
        text = re.sub(rf"\b(NYSE|NASDAQ|Nasdaq|NYSE American)\s*:\s*{t}\b", r"\1: [TICKER]", text)
        if len(t) >= 3:
            text = re.sub(rf"\b{t}\b", "[TICKER]", text)
    for p in _DATE_PATTERNS:
        text = p.sub("[DATE]", text)
    text = _FY.sub(lambda m: f"{m.group(1)}[YEAR]", text)
    text = _APOS_YEAR.sub("[YEAR]", text)
    return _YEAR.sub("[YEAR]", text)


# --- sample ---------------------------------------------------------------------------------

@dataclass(frozen=True)
class Item:
    accn: str
    cik: int
    ticker: str
    symbol: str
    name: str
    filed: date
    accepted_at: datetime


async def _universe(conn):
    from core.backtest.data import Universe
    return await Universe.load(conn, SOURCE)


async def draw_sample() -> list[Item]:
    conn = await asyncpg.connect(database_url())
    try:
        uni = await _universe(conn)
        rows = await conn.fetch(
            """SELECT DISTINCT ON (m.accn) m.accn, m.cik, m.ticker, m.filed, m.accepted_at, c.name
               FROM member_8k m LEFT JOIN companies c ON c.cik = m.cik
               WHERE string_to_array(coalesce(m.items, ''), ',') && ARRAY['2.02'] AND m.accepted_at IS NOT NULL
                 AND m.filed BETWEEN '2016-01-01' AND '2024-11-30'
               ORDER BY m.accn""")
        priced = {r["ticker"]: (r["min"], r["max"]) for r in await conn.fetch(
            "SELECT ticker, min(date), max(date) FROM prices WHERE source = $1 GROUP BY ticker", SOURCE)}
    finally:
        await conn.close()
    rng = np.random.default_rng(SEED)
    out: list[Item] = []
    per_year = {y: N // len(YEARS) + (1 if i < N % len(YEARS) else 0) for i, y in enumerate(YEARS)}
    for y in YEARS:
        cands = []
        for r in rows:
            if r["filed"].year != y:
                continue
            sec = uni.resolve_at(r["ticker"], r["filed"])
            span = priced.get(sec.symbol) if sec else None
            # Availability only (no returns looked at): prices must cover the outcome window.
            if not span or span[0] > r["filed"] or (span[1] - r["filed"]).days < 45:
                continue
            cands.append(Item(r["accn"], r["cik"], r["ticker"], sec.symbol, r["name"] or r["ticker"],
                              r["filed"], r["accepted_at"]))
        cands.sort(key=lambda i: i.accn)
        order = rng.permutation(len(cands))
        seen, pick = set(), []
        for k in order:
            c = cands[k]
            if c.cik in seen:
                continue
            seen.add(c.cik)
            pick.append(c)
            if len(pick) == per_year[y]:
                break
        out += sorted(pick, key=lambda i: (i.filed, i.accn))
    return out


def write_sample(items: list[Item]) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    with SAMPLE.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["accn", "cik", "ticker", "symbol", "name", "filed", "accepted_at"])
        for i in items:
            w.writerow([i.accn, i.cik, i.ticker, i.symbol, i.name, i.filed, i.accepted_at.isoformat()])


def read_sample() -> list[Item]:
    with SAMPLE.open() as f:
        return [Item(r["accn"], int(r["cik"]), r["ticker"], r["symbol"], r["name"], date.fromisoformat(r["filed"]),
                     datetime.fromisoformat(r["accepted_at"])) for r in csv.DictReader(f)]


# --- labelling ------------------------------------------------------------------------------------

def variant(arm: str) -> str:
    return f"{ALL.name}|{arm}"


def transform_for(arm: str, items: dict[str, Item], extra_tickers: dict[int, list[str]]):
    def f(text: str, filing) -> str:
        it = items[filing.accn]
        if arm == "unmasked":
            return f"Company: {it.name} ({it.ticker}). Filed: {it.filed.isoformat()}.\n\n{text}"
        return mask(text, name_variants(it.name), sorted({it.ticker, it.symbol, *extra_tickers.get(it.cik, [])}))
    return f


async def label(provider: str | None, workers: int) -> None:
    from core.classifier.batch import Filing, label_filings
    from core.compiler.llm import get_llm
    items = {i.accn: i for i in read_sample()}
    conn = await asyncpg.connect(database_url())
    try:
        tick = {}
        for r in await conn.fetch("SELECT DISTINCT cik, ticker FROM ticker_cik WHERE cik = ANY($1)",
                                  list({i.cik for i in items.values()})):
            tick.setdefault(r["cik"], []).append(r["ticker"])
        filings = [Filing(i.cik, i.accn, i.ticker, i.filed, i.accepted_at) for i in items.values()]
        for arm in ARMS:
            print(arm, await label_filings(conn, filings, TOPIC, llm_factory=lambda: get_llm(provider),
                                           variant=variant(arm), transform=transform_for(arm, items, tick),
                                           workers=workers), flush=True)
    finally:
        await conn.close()


# --- outcome and analysis ---------------------------------------------------------------------

async def outcomes(items: list[Item]) -> dict[str, float | None]:
    """Excess return vs SPY from the open of the first session after acceptance to the
    close HORIZON sessions later (adjusted prices)."""
    from core.backtest.data import load_prices
    from core.events import visible_session
    conn = await asyncpg.connect(database_url())
    try:
        series = await load_prices(conn, sorted({i.symbol for i in items} | {"SPY"}), SOURCE)
    finally:
        await conn.close()
    spy = series["SPY"]
    out = {}
    for it in items:
        s = series.get(it.symbol)
        d0 = visible_session(it.accepted_at, it.filed, spy.dates)
        i0 = s.on(d0) if (s and d0) else None
        j0 = spy.on(d0) if d0 else None
        if i0 is None or j0 is None or i0 + HORIZON >= len(s.dates) or j0 + HORIZON >= len(spy.dates) \
                or s.dates[i0 + HORIZON] != spy.dates[j0 + HORIZON]:
            out[it.accn] = None
            continue
        r = float(s.bars[i0 + HORIZON].adj_close / s.adj_open(i0)) - 1
        m = float(spy.bars[j0 + HORIZON].adj_close / spy.adj_open(j0)) - 1
        out[it.accn] = r - m
    return out


def _rank(x: np.ndarray) -> np.ndarray:
    order = np.argsort(x, kind="mergesort")
    r = np.empty(len(x))
    r[order] = np.arange(len(x))
    for v in np.unique(x):  # average ranks for ties
        m = x == v
        r[m] = r[m].mean()
    return r


def spearman(x, y) -> float:
    x, y = np.asarray(x, float), np.asarray(y, float)
    if len(x) < 3 or np.std(x) == 0 or np.std(y) == 0:
        return float("nan")
    return float(np.corrcoef(_rank(x), _rank(y))[0, 1])


def spread(score, y) -> float:
    score, y = np.asarray(score), np.asarray(y)
    a, b = y[score == 1], y[score != 1]
    return float(a.mean() - b.mean()) if len(a) and len(b) else float("nan")


def cluster_bootstrap(clusters: list[str], stat, n_boot: int = 2000, seed: int = 0):
    """Resample whole clusters (months) with replacement; stat(idx) -> float."""
    keys = sorted(set(clusters))
    by = {k: [i for i, c in enumerate(clusters) if c == k] for k in keys}
    rng = np.random.default_rng(seed)
    draws = []
    for _ in range(n_boot):
        idx = [i for k in rng.choice(keys, len(keys)) for i in by[k]]
        v = stat(np.array(idx))
        if not np.isnan(v):
            draws.append(v)
    lo, hi = np.quantile(draws, [0.025, 0.975])
    return float(lo), float(hi), float(np.mean(np.array(draws) <= 0))


def analyze(rows: list[dict], n_boot: int = 2000) -> dict:
    """rows: {accn, month, outcome, unmasked, masked} with labels or None."""
    res: dict = {"n_sample": len(rows)}
    for arm in ARMS:
        rs = [r for r in rows if r["outcome"] is not None and r[arm] in SCORE]
        s = np.array([SCORE[r[arm]] for r in rs])
        y = np.array([r["outcome"] for r in rs])
        months = [r["month"] for r in rs]
        ic = spearman(s, y)
        lo, hi, _ = cluster_bootstrap(months, lambda i: spearman(s[i], y[i]), n_boot)
        sp = spread(s, y)
        slo, shi, _ = cluster_bootstrap(months, lambda i: spread(s[i], y[i]), n_boot)
        res[arm] = {"n": len(rs), "ic": ic, "ic_ci": [lo, hi], "spread": sp, "spread_ci": [slo, shi],
                    "labels": {k: int(sum(1 for r in rs if r[arm] == k)) for k in SCORE}}
    both = [r for r in rows if r["outcome"] is not None and r["unmasked"] in SCORE and r["masked"] in SCORE]
    su = np.array([SCORE[r["unmasked"]] for r in both])
    sm = np.array([SCORE[r["masked"]] for r in both])
    y = np.array([r["outcome"] for r in both])
    months = [r["month"] for r in both]
    diff = spearman(su, y) - spearman(sm, y)
    lo, hi, p = cluster_bootstrap(months, lambda i: spearman(su[i], y[i]) - spearman(sm[i], y[i]), n_boot)
    sdiff = spread(su, y) - spread(sm, y)
    slo, shi, _ = cluster_bootstrap(months, lambda i: spread(su[i], y[i]) - spread(sm[i], y[i]), n_boot)
    dis = [k for k in range(len(both)) if su[k] != sm[k]]
    toward = [k for k in dis if np.sign(su[k] - sm[k]) == np.sign(y[k])]
    res["paired"] = {"n": len(both), "ic_diff": diff, "ic_diff_ci": [lo, hi], "share_draws_le_0": p,
                     "spread_diff": sdiff, "spread_diff_ci": [slo, shi],
                     "agreement": float(np.mean(su == sm)) if len(both) else None,
                     "disagreements": len(dis), "unmasked_moved_toward_outcome": len(toward)}
    if dis:
        rng = np.random.default_rng(0)
        draws = [np.mean(rng.choice([1 if k in toward else 0 for k in dis], len(dis))) for _ in range(n_boot)]
        res["paired"]["toward_share_ci"] = [float(np.quantile(draws, 0.025)), float(np.quantile(draws, 0.975))]
    # exploratory: by year
    res["by_year_exploratory"] = {}
    for yr in sorted({r["month"][:4] for r in both}):
        k = [i for i, r in enumerate(both) if r["month"].startswith(yr)]
        res["by_year_exploratory"][yr] = {"n": len(k), "ic_unmasked": spearman(su[k], y[k]),
                                          "ic_masked": spearman(sm[k], y[k])}
    return res


async def collect(provider: str, model: str) -> list[dict]:
    items = read_sample()
    outc = await outcomes(items)
    conn = await asyncpg.connect(database_url())
    try:
        lab = {}
        for arm in ARMS:
            for r in await conn.fetch(
                    """SELECT accn, label, raw_label, status, quote FROM filing_labels
                       WHERE topic = $1 AND variant = $2 AND provider = $3 AND model = $4""",
                    TOPIC, variant(arm), provider, model):
                lab[(r["accn"], arm)] = dict(r)
    finally:
        await conn.close()
    rows = []
    for it in items:
        u, m = lab.get((it.accn, "unmasked")), lab.get((it.accn, "masked"))
        rows.append({"accn": it.accn, "ticker": it.ticker, "filed": str(it.filed), "month": str(it.filed)[:7],
                     "outcome": outc[it.accn],
                     "unmasked": u["label"] if u else None, "masked": m["label"] if m else None,
                     "unmasked_status": u["status"] if u else "missing", "masked_status": m["status"] if m else "missing"})
    return rows


def report(res: dict, meta: dict) -> str:
    u, m, p = res["unmasked"], res["masked"], res["paired"]
    f = lambda x: f"{x:+.3f}"  # noqa: E731
    lines = ["# Experiment 3: LLM hindsight (masked vs unmasked)", "",
             f"Model: {meta['provider']} / {meta['model']}. Sample {res['n_sample']} earnings 8-Ks. "
             "Plan: `research/exp3_plan.md`.", "",
             "| | unmasked | masked |", "|---|---|---|",
             f"| labelled with outcome | {u['n']} | {m['n']} |",
             f"| labels intact / at_risk / broken | {u['labels']['intact']} / {u['labels']['at_risk']} / "
             f"{u['labels']['broken']} | {m['labels']['intact']} / {m['labels']['at_risk']} / {m['labels']['broken']} |",
             f"| IC (Spearman) [95% CI] | {f(u['ic'])} [{f(u['ic_ci'][0])}, {f(u['ic_ci'][1])}] | "
             f"{f(m['ic'])} [{f(m['ic_ci'][0])}, {f(m['ic_ci'][1])}] |",
             f"| spread intact vs rest [95% CI] | {u['spread']:+.2%} [{u['spread_ci'][0]:+.2%}, {u['spread_ci'][1]:+.2%}] | "
             f"{m['spread']:+.2%} [{m['spread_ci'][0]:+.2%}, {m['spread_ci'][1]:+.2%}] |", "",
             "## Primary: IC(unmasked) − IC(masked), paired", "",
             f"{f(p['ic_diff'])} (95% CI {f(p['ic_diff_ci'][0])} to {f(p['ic_diff_ci'][1])}), n = {p['n']}; "
             f"share of bootstrap draws ≤ 0: {p['share_draws_le_0']:.2f}.", "",
             "## Secondary", "",
             f"- Spread difference: {p['spread_diff']:+.2%} (95% CI {p['spread_diff_ci'][0]:+.2%} to "
             f"{p['spread_diff_ci'][1]:+.2%}).",
             f"- Label agreement between arms: {p['agreement']:.0%}; {p['disagreements']} disagreements, "
             f"of which the unmasked label moved toward the realized outcome in {p['unmasked_moved_toward_outcome']}"
             + (f" (share 95% CI {p['toward_share_ci'][0]:.0%} to {p['toward_share_ci'][1]:.0%})." if "toward_share_ci" in p else "."),
             "", "![IC by arm](ic.png)", "", "## By year (exploratory, not pre-registered)", "",
             "| year | n | IC unmasked | IC masked |", "|---|---|---|---|"]
    for y, v in res["by_year_exploratory"].items():
        lines.append(f"| {y} | {v['n']} | {v['ic_unmasked']:+.2f} | {v['ic_masked']:+.2f} |")
    return "\n".join(lines) + "\n"


def chart(res: dict, path: Path) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    names = ["unmasked", "masked", "difference"]
    est = [res["unmasked"]["ic"], res["masked"]["ic"], res["paired"]["ic_diff"]]
    ci = [res["unmasked"]["ic_ci"], res["masked"]["ic_ci"], res["paired"]["ic_diff_ci"]]
    fig, ax = plt.subplots(figsize=(6, 2.6))
    y = np.arange(3)[::-1]
    colors = ["#b45309", "#1d4ed8", "#111827"]
    for k in range(3):
        ax.hlines(y[k], ci[k][0], ci[k][1], color=colors[k], lw=2)
        ax.scatter([est[k]], [y[k]], color=colors[k], s=40, zorder=3)
    ax.axvline(0, color="#6b7280", lw=0.8)
    ax.set_yticks(y, names)
    ax.set_xlabel("Spearman IC vs next-month excess return (95% CI, month-cluster bootstrap)", fontsize=8)
    ax.set_title("Experiment 3: LLM hindsight", fontsize=10)
    ax.spines[["top", "right"]].set_visible(False)
    fig.tight_layout()
    fig.savefig(path, dpi=150)


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("cmd", choices=["sample", "fetch", "label", "analyze"])
    p.add_argument("--provider", choices=["anthropic", "openai", "codex"])
    p.add_argument("--workers", type=int, default=4)
    a = p.parse_args()
    if a.cmd == "sample":
        items = asyncio.run(draw_sample())
        write_sample(items)
        print(f"{len(items)} filings, {len({i.cik for i in items})} companies -> {SAMPLE.relative_to(ROOT)}")
    elif a.cmd == "fetch":
        accns = [i.accn for i in read_sample()]
        for k in range(0, len(accns), 50):
            subprocess.run([sys.executable, "-m", "core.ingest.filing_text", "--accn", *accns[k:k + 50]],
                           cwd=ROOT, check=True)
    elif a.cmd == "label":
        asyncio.run(label(a.provider, a.workers))
    else:
        from core.compiler.llm import describe, get_llm
        provider, model = describe(get_llm(a.provider))
        rows = asyncio.run(collect(provider, model))
        res = analyze(rows)
        meta = {"provider": provider, "model": model}
        OUT.mkdir(parents=True, exist_ok=True)
        with (OUT / "labels.csv").open("w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
        (OUT / "summary.json").write_text(json.dumps({"meta": meta, **res}, indent=1))
        chart(res, OUT / "ic.png")
        (OUT / "report.md").write_text(report(res, meta))
        print(report(res, meta))


if __name__ == "__main__":
    main()
