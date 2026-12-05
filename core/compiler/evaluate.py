"""Compiler eval (T15): run the eval set, score it, write a report.

    uv run python -m core.compiler.evaluate --cases p01_fcf_yield,a01_cheap_growth   # a few
    uv run python -m core.compiler.evaluate                                           # all
    uv run python -m core.compiler.evaluate --score-only research/results/compiler_eval/<run>

Real LLM calls (the provider from ASOF_LLM_PROVIDER, or --provider). The metric
definitions are fixed in evals/compiler/PLAN.md; this module implements them:

  field accuracy        a spec is flattened into a fixed list of fields (canonicalize);
                        each field is right or wrong. Reported over all fields, over the
                        fields where the gold differs from the spec default (the hard
                        ones), and as the exact-spec rate.
  backtest equivalence  the predicted and gold specs give the same equity curve over a
                        fixed window. Identical canonical specs count as equivalent
                        without a run; specs with event conditions are not testable yet.
  clarification         positives are the ambiguous cases. A case "asks" if the first
                        compile (no clarifications) returns needs_clarification.
                        Precision and recall over ambiguous + precise cases.
  inexpressible         share of inexpressible cases returned as inexpressible.

Ambiguous cases are compiled a second time with the case's scripted answer, and that
spec is scored against the gold like a precise case.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable

import yaml

from core.compiler import compile_strategy
from core.spec import EventCondition, MetricCondition, Strategy

ROOT = Path(__file__).resolve().parents[2]
CASES_PATH = ROOT / "evals/compiler/cases.yaml"
RESULTS_DIR = ROOT / "research/results/compiler_eval"
BACKTEST_WINDOW = (date(2019, 1, 1), date(2024, 12, 31))


# --- cases ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Case:
    id: str
    kind: str  # precise | ambiguous | inexpressible
    text: str
    gold: Strategy | None = None
    answer: str | None = None
    why: str | None = None


def load_cases(path: Path = CASES_PATH) -> list[Case]:
    raw = yaml.safe_load(path.read_text())
    out = []
    for c in raw:
        gold = None
        if c.get("gold") is not None:
            gold = Strategy.model_validate({"name": c["id"], "description": c["text"], **c["gold"]})
        out.append(Case(id=c["id"], kind=c["kind"], text=" ".join(c["text"].split()), gold=gold,
                        answer=c.get("answer"), why=c.get("why")))
    ids = [c.id for c in out]
    assert len(ids) == len(set(ids)), "duplicate case ids"
    return out


def cases_hash(path: Path = CASES_PATH) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


# --- canonical form and field accuracy ------------------------------------------------

def _cond(c: MetricCondition | EventCondition) -> tuple:
    if isinstance(c, MetricCondition):
        return ("metric", c.metric, c.op, round(c.value, 6), c.for_quarters)
    # Topic is free text and isn't scored; label and window are.
    return ("event", c.label, c.within_days)


def _conds(cs) -> tuple:
    return tuple(sorted(_cond(c) for c in cs))


def canonicalize(s: Strategy) -> dict[str, Any]:
    """Every scored field of a spec, defaults filled in. Name, description and kill
    criterion ids/descriptions are not scored; lists are compared as sorted multisets;
    cluster names are ignored (only which tickers are grouped)."""
    fv = s.fair_value
    sz = s.sizing
    out: dict[str, Any] = {
        "universe.kind": s.universe.kind,
        "universe.tickers": tuple(sorted(t.upper() for t in s.universe.tickers)),
        "universe.membership": s.universe.membership,
        "rebalance": s.rebalance,
        "entry": _conds(s.entry),
        "exit": _conds(s.exit),
        "kill_criteria": tuple(sorted((_cond(k.when), k.action) for k in s.kill_criteria)),
        "fair_value.present": fv is not None,
    }
    for k in ("normalize_years", "discount_rate", "my_growth", "horizon_years", "terminal_growth"):
        v = getattr(fv, k) if fv else None
        out[f"fair_value.{k}"] = round(v, 6) if isinstance(v, float) else v
    for k in ("method", "max_positions", "initial_weight", "max_weight_per_name", "max_adds",
              "min_days_between_adds", "max_weight_per_cluster", "max_gross"):
        v = getattr(sz, k)
        out[f"sizing.{k}"] = round(v, 6) if isinstance(v, float) else v
    out["sizing.clusters"] = tuple(sorted(tuple(sorted(t.upper() for t in ts)) for ts in sz.clusters.values()))
    out["costs.bps_per_side"] = round(s.costs.bps_per_side, 6)
    return out


FIELDS = tuple(canonicalize(Strategy.model_validate(
    {"name": "x", "description": "x", "universe": {"kind": "sp500"},
     "entry": [{"metric": "roe", "op": ">", "value": 0}]})))


def default_fields(gold: Strategy) -> set[str]:
    """Fields where the gold equals what an empty spec would have: the text was silent."""
    blank = canonicalize(Strategy.model_validate(
        {"name": "x", "description": "x", "universe": {"kind": gold.universe.kind,
                                                       "tickers": gold.universe.tickers},
         "entry": [{"metric": "roe", "op": ">", "value": 0}]}))
    g = canonicalize(gold)
    # Entry is never "default": it's always stated. Universe kind/tickers likewise.
    return {k for k in FIELDS if g[k] == blank[k] and k not in ("entry", "universe.kind", "universe.tickers")}


def field_scores(pred: Strategy | None, gold: Strategy) -> dict[str, bool]:
    if pred is None:
        return {k: False for k in FIELDS}
    p, g = canonicalize(pred), canonicalize(gold)
    return {k: p[k] == g[k] for k in FIELDS}


# --- running ---------------------------------------------------------------------------

@dataclass
class Attempt:
    """One compile of one case under one verifier setting."""
    case: str
    kind: str
    verify: bool
    round: str  # "first" (no clarifications) | "answered" (with the scripted answer)
    status: str
    spec: dict | None = None
    question: str | None = None
    reason: str | None = None
    assumptions: list[str] = field(default_factory=list)
    trace: list[dict] = field(default_factory=list)
    llm_calls: int = 0
    seconds: float = 0.0
    error: str | None = None


def run_case(case: Case, llm, verify: bool) -> list[Attempt]:
    out = []

    def attempt(rnd: str, clarifications) -> Attempt:
        n0, t0 = len(getattr(llm, "calls", [])), time.monotonic()
        try:
            r = compile_strategy(case.text, llm=llm, clarifications=clarifications, verify=verify)
            a = Attempt(case.id, case.kind, verify, rnd, r.status,
                        spec=r.spec.model_dump(mode="json") if r.spec else None,
                        question=r.question, reason=r.reason, assumptions=r.assumptions, trace=r.trace)
        except Exception as e:  # keep the run going; the error is part of the record
            a = Attempt(case.id, case.kind, verify, rnd, "failed", error=f"{type(e).__name__}: {e}")
        a.llm_calls = len(getattr(llm, "calls", [])) - n0
        a.seconds = round(time.monotonic() - t0, 1)
        return a

    first = attempt("first", None)
    out.append(first)
    if case.kind == "ambiguous":
        q = first.question or "Can you make the strategy precise?"
        out.append(attempt("answered", [(q, case.answer)]))
    return out


def run_all(cases: list[Case], llm_factory: Callable[[], Any], verify_settings: list[bool],
            workers: int = 4) -> tuple[list[Attempt], list]:
    jobs = [(c, v) for v in verify_settings for c in cases]
    llms: dict[int, Any] = {}

    def go(job):
        import threading
        tid = threading.get_ident()
        if tid not in llms:
            llms[tid] = llm_factory()
        c, v = job
        res = run_case(c, llms[tid], v)
        for a in res:
            print(f"  {a.case:28s} verify={'on ' if a.verify else 'off'} {a.round:8s} {a.status}", flush=True)
        return res

    with ThreadPoolExecutor(workers) as ex:
        results = [a for res in ex.map(go, jobs) for a in res]
    calls = [c for l in llms.values() for c in getattr(l, "calls", [])]
    return results, calls


# --- scoring ---------------------------------------------------------------------------

def _ratio(n: int, d: int) -> float | None:
    return n / d if d else None


def scored_spec(a: Attempt, case: Case) -> Strategy | None:
    if a.spec is None:
        return None
    return Strategy.model_validate(a.spec)


Equivalence = Callable[[Strategy, Strategy], "bool | None"]


def score(cases: list[Case], attempts: list[Attempt], equivalent: Equivalence | None = None) -> dict:
    """All metrics, per verifier setting. `equivalent(pred, gold)` returns True/False, or
    None when it can't be tested; it's only called when the canonical specs differ."""
    by_case = {c.id: c for c in cases}
    report: dict[str, Any] = {}
    for verify in sorted({a.verify for a in attempts}, reverse=True):
        rows = [a for a in attempts if a.verify == verify]
        key = "verifier_on" if verify else "verifier_off"

        # Clarification: first round of ambiguous (positive) and precise (negative) cases.
        first = {a.case: a for a in rows if a.round == "first"}
        tp = sum(1 for cid, a in first.items() if by_case[cid].kind == "ambiguous" and a.status == "needs_clarification")
        fn = sum(1 for cid, a in first.items() if by_case[cid].kind == "ambiguous" and a.status != "needs_clarification")
        fp = sum(1 for cid, a in first.items() if by_case[cid].kind == "precise" and a.status == "needs_clarification")
        false_asks = [cid for cid, a in first.items() if by_case[cid].kind == "precise" and a.status == "needs_clarification"]
        missed = [cid for cid, a in first.items() if by_case[cid].kind == "ambiguous" and a.status != "needs_clarification"]

        # Inexpressible detection.
        inex = [a for cid, a in first.items() if by_case[cid].kind == "inexpressible"]
        inex_ok = [a.case for a in inex if a.status == "inexpressible"]

        # Field accuracy: precise (first round) + ambiguous (answered round).
        graded = [a for a in rows if (by_case[a.case].kind == "precise" and a.round == "first")
                  or (by_case[a.case].kind == "ambiguous" and a.round == "answered")]
        per_field: Counter = Counter()
        per_field_n: Counter = Counter()
        right = total = hard_right = hard_total = exact = compiled = 0
        equiv = Counter()
        cases_out = []
        for a in graded:
            c = by_case[a.case]
            pred = scored_spec(a, c) if a.status == "compiled" else None
            compiled += pred is not None
            fs = field_scores(pred, c.gold)
            defaults = default_fields(c.gold)
            for k, ok in fs.items():
                per_field[k] += ok
                per_field_n[k] += 1
                right += ok
                total += 1
                if k not in defaults:
                    hard_right += ok
                    hard_total += 1
            is_exact = pred is not None and all(fs.values())
            exact += is_exact
            if pred is None:
                eq = False
            elif is_exact:
                eq = True
            elif equivalent is None:
                eq = None
            else:
                eq = equivalent(pred, c.gold)
            equiv["untested" if eq is None else ("equivalent" if eq else "different")] += 1
            cases_out.append({"case": a.case, "status": a.status, "exact": is_exact, "equivalent": eq,
                              "wrong_fields": [k for k, ok in fs.items() if not ok]})

        tested = equiv["equivalent"] + equiv["different"]
        report[key] = {
            "clarification": {"tp": tp, "fp": fp, "fn": fn, "precision": _ratio(tp, tp + fp),
                              "recall": _ratio(tp, tp + fn), "false_asks": false_asks, "missed": missed},
            "inexpressible": {"n": len(inex), "detected": len(inex_ok),
                              "rate": _ratio(len(inex_ok), len(inex)),
                              "missed": [a.case for a in inex if a.status != "inexpressible"]},
            "fields": {"graded_specs": len(graded), "compiled": compiled,
                       "accuracy": _ratio(right, total), "accuracy_non_default": _ratio(hard_right, hard_total),
                       "exact_spec_rate": _ratio(exact, len(graded)),
                       "per_field": {k: _ratio(per_field[k], per_field_n[k]) for k in FIELDS}},
            "backtest_equivalence": {**equiv, "rate_of_tested": _ratio(equiv["equivalent"], tested)},
            "cases": cases_out,
        }
    return report


# --- backtest equivalence ---------------------------------------------------------------

def make_equivalence(window=BACKTEST_WINDOW) -> Equivalence:
    """Runs both specs through the PIT backtest; same equity curve (to 1e-9) = equivalent."""
    from core.backtest import run
    from core.backtest.rules import uses_events
    import asyncpg

    from core.db import database_url

    cache: dict[str, list] = {}

    async def curve(conn, s: Strategy):
        k = json.dumps(canonicalize(s), sort_keys=True, default=str)
        if k not in cache:
            r = await run(conn, s, *window)
            cache[k] = [v for _, v in r.equity]
        return cache[k]

    def equivalent(pred: Strategy, gold: Strategy) -> bool | None:
        if uses_events(pred) or uses_events(gold):
            return None

        async def go():
            conn = await asyncpg.connect(database_url())
            try:
                a, b = await curve(conn, pred), await curve(conn, gold)
            finally:
                await conn.close()
            return len(a) == len(b) and all(math.isclose(x, y, rel_tol=1e-9) for x, y in zip(a, b))
        return asyncio.run(go())
    return equivalent


# --- report ----------------------------------------------------------------------------

def _pct(x) -> str:
    return "n/a" if x is None else f"{100 * x:.1f}%"


def discordant(report: dict) -> dict[str, int]:
    """Per-case exact-spec agreement between the two verifier settings."""
    on = {c["case"]: c["exact"] for c in report["verifier_on"]["cases"]}
    off = {c["case"]: c["exact"] for c in report["verifier_off"]["cases"]}
    both = set(on) & set(off)
    return {"on_only": sum(on[c] and not off[c] for c in both),
            "off_only": sum(off[c] and not on[c] for c in both),
            "both": sum(on[c] and off[c] for c in both),
            "neither": sum(not on[c] and not off[c] for c in both)}


def render(report: dict, meta: dict) -> str:
    lines = [f"# Compiler eval: {meta['provider']} / {meta['model']}", "",
             f"Run {meta['run_id']}, cases {meta['n_cases']} (hash {meta['cases_hash']}), "
             f"{meta['llm_calls']} LLM calls, {meta['input_tokens']:,} input / {meta['output_tokens']:,} "
             f"output tokens ({meta['cache_read_tokens']:,} cached).", ""]
    if meta.get("cost_usd") is not None:
        lines += [f"Estimated cost: ${meta['cost_usd']:.2f}.", ""]
    keys = list(report)
    lines += ["| metric | " + " | ".join(k.replace("_", " ") for k in keys) + " |",
              "|---|" + "---|" * len(keys)]

    def row(name, f):
        lines.append(f"| {name} | " + " | ".join(f(report[k]) for k in keys) + " |")
    row("field accuracy (all fields)", lambda r: _pct(r["fields"]["accuracy"]))
    row("field accuracy (fields the text sets)", lambda r: _pct(r["fields"]["accuracy_non_default"]))
    row("exact spec", lambda r: _pct(r["fields"]["exact_spec_rate"]))
    row("compiled / graded", lambda r: f"{r['fields']['compiled']} / {r['fields']['graded_specs']}")
    row("backtest equivalent (of tested)", lambda r: _pct(r["backtest_equivalence"]["rate_of_tested"]))
    row("backtest untested (events)", lambda r: str(r["backtest_equivalence"].get("untested", 0)))
    row("clarification precision", lambda r: _pct(r["clarification"]["precision"]))
    row("clarification recall", lambda r: _pct(r["clarification"]["recall"]))
    row("inexpressible detected", lambda r: f"{r['inexpressible']['detected']} / {r['inexpressible']['n']}")
    if {"verifier_on", "verifier_off"} <= set(report):
        d = discordant(report)
        lines += ["", f"Exact spec, paired by case: verifier on right / off wrong: {d['on_only']}; "
                      f"on wrong / off right: {d['off_only']}; both right: {d['both']}; "
                      f"both wrong: {d['neither']}."]
    for k in keys:
        r = report[k]
        lines += ["", f"## {k.replace('_', ' ')}", ""]
        lines.append(f"- false asks (precise cases): {', '.join(r['clarification']['false_asks']) or 'none'}")
        lines.append(f"- missed questions (ambiguous cases): {', '.join(r['clarification']['missed']) or 'none'}")
        lines.append(f"- inexpressible missed: {', '.join(r['inexpressible']['missed']) or 'none'}")
        wrong = [c for c in r["cases"] if not c["exact"]]
        lines.append(f"- specs not exact ({len(wrong)}):")
        for c in wrong:
            lines.append(f"  - {c['case']} ({c['status']}, equivalent={c['equivalent']}): "
                         f"{', '.join(c['wrong_fields'])}")
    return "\n".join(lines) + "\n"


def _write(run_dir: Path, cases, attempts, meta, equivalence: bool) -> dict:
    report = score(cases, attempts, make_equivalence() if equivalence else None)
    (run_dir / "report.json").write_text(json.dumps({"meta": meta, "report": report}, indent=1, default=str))
    (run_dir / "report.md").write_text(render(report, meta))
    return report


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--cases", help="comma-separated case ids (default: all)")
    p.add_argument("--verify", choices=["both", "on", "off"], default="both")
    p.add_argument("--provider", choices=["anthropic", "openai", "codex"])
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--no-backtest", action="store_true", help="skip backtest equivalence (no Postgres)")
    p.add_argument("--price-in", type=float, help="USD per million input tokens, for the cost estimate")
    p.add_argument("--price-cached", type=float, help="USD per million cached input tokens")
    p.add_argument("--price-out", type=float, help="USD per million output tokens")
    p.add_argument("--score-only", type=Path, help="re-score an earlier run directory")
    args = p.parse_args()

    cases = load_cases()
    if args.score_only:
        run_dir = args.score_only
        attempts = [Attempt(**json.loads(l)) for l in (run_dir / "attempts.jsonl").read_text().splitlines()]
        meta = json.loads((run_dir / "report.json").read_text())["meta"]
        print(render(_write(run_dir, cases, attempts, meta, not args.no_backtest), meta))
        return

    from core.compiler.llm import get_llm
    if args.cases:
        want = set(args.cases.split(","))
        unknown = want - {c.id for c in cases}
        if unknown:
            raise SystemExit(f"unknown case ids: {sorted(unknown)}")
        cases = [c for c in cases if c.id in want]
    settings = {"both": [True, False], "on": [True], "off": [False]}[args.verify]
    probe = get_llm(args.provider)
    provider = {"AnthropicLLM": "anthropic", "OpenAILLM": "openai", "CodexCLILLM": "codex"}[type(probe).__name__]
    print(f"{len(cases)} cases x {len(settings)} verifier settings on {provider} / {probe.model or 'default model'}")
    attempts, calls = run_all(cases, lambda: get_llm(args.provider), settings, args.workers)

    model = probe.model or "codex-default"
    limited = [a for a in attempts if a.error and "LLMUsageLimit" in a.error]
    if limited:
        print(f"WARNING: {len(limited)} attempts hit a usage limit; rerun those cases with --cases later.")
    run_id = f"{datetime.now():%Y%m%d-%H%M%S}_{provider}_{model}".replace("/", "-")
    run_dir = RESULTS_DIR / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "attempts.jsonl").write_text("".join(json.dumps(asdict(a), default=str) + "\n" for a in attempts))
    tin = sum(c.input_tokens for c in calls)
    tcached = sum(c.cache_read_tokens for c in calls)
    tout = sum(c.output_tokens for c in calls)
    cost = None
    if args.price_in is not None and args.price_out is not None:
        cached_price = args.price_cached if args.price_cached is not None else args.price_in
        # OpenAI reports cached tokens inside input_tokens; Anthropic reports them apart.
        uncached = tin - tcached if provider == "openai" else tin
        cost = (uncached * args.price_in + tcached * cached_price + tout * args.price_out) / 1e6
    meta = {"run_id": run_id, "provider": provider, "model": model, "usage_limited": [a.case for a in limited], "cases_hash": cases_hash(),
            "n_cases": len(cases), "case_ids": [c.id for c in cases], "verify": settings,
            "llm_calls": len(calls), "input_tokens": tin, "output_tokens": tout,
            "cache_read_tokens": tcached, "cost_usd": cost,
            "backtest_window": [str(d) for d in BACKTEST_WINDOW]}
    print(render(_write(run_dir, cases, attempts, meta, not args.no_backtest), meta))
    print(f"wrote {run_dir.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
