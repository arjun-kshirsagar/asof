"""Compiler eval harness (T15): the case file, the canonical form and the scoring rules."""
from collections import Counter

from core.compiler import ClarifierOut, DrafterOut, VerifierOut
from core.compiler.evaluate import (FIELDS, Attempt, Case, canonicalize, default_fields, discordant,
                                    field_scores, load_cases, make_equivalence, render, run_case, score)
from core.compiler.wire import WireStrategy
from core.spec import Strategy


def spec(**over) -> Strategy:
    base = {"name": "x", "description": "x", "universe": {"kind": "sp500"},
            "entry": [{"metric": "fcf_yield", "op": ">", "value": 0.06}]}
    return Strategy.model_validate({**base, **over})


def test_case_file_is_valid_and_balanced():
    cases = load_cases()
    kinds = Counter(c.kind for c in cases)
    assert len(cases) >= 40 and kinds["ambiguous"] >= 8 and kinds["inexpressible"] >= 1
    assert "p03_googl_meta_thesis" in {c.id for c in cases}
    for c in cases:
        assert (c.gold is not None) == (c.kind != "inexpressible"), c.id
        assert (c.answer is not None) == (c.kind == "ambiguous"), c.id


def test_canonical_form_ignores_names_order_and_cluster_labels():
    a = spec(entry=[{"metric": "roe", "op": ">", "value": 0.1}, {"metric": "pb", "op": "<", "value": 2}],
             kill_criteria=[{"id": "one", "description": "a", "action": "exit",
                             "when": {"metric": "roe", "op": "<", "value": 0.05, "for_quarters": 2}}],
             sizing={"clusters": {"ads": ["GOOGL", "META"]}})
    b = spec(entry=[{"metric": "pb", "op": "<", "value": 2.0}, {"metric": "roe", "op": ">", "value": 0.1}],
             kill_criteria=[{"id": "other", "description": "b", "action": "exit",
                             "when": {"metric": "roe", "op": "<", "value": 0.05, "for_quarters": 2}}],
             sizing={"clusters": {"big_tech": ["META", "GOOGL"]}})
    assert canonicalize(a) == canonicalize(b)
    assert all(field_scores(a, b).values())


def test_field_scores_name_the_wrong_fields():
    gold = spec(exit=[{"metric": "fcf_yield", "op": "<", "value": 0.03}])
    pred = spec(exit=[{"metric": "fcf_yield", "op": "<=", "value": 0.03}], rebalance="weekly")
    wrong = {k for k, ok in field_scores(pred, gold).items() if not ok}
    assert wrong == {"exit", "rebalance"}
    assert not any(field_scores(None, gold).values())


def test_event_topic_is_not_scored_but_label_is():
    def k(topic, label):
        return spec(kill_criteria=[{"id": "e", "description": "d", "action": "review",
                                    "when": {"topic": topic, "label": label, "within_days": 90}}])
    assert field_scores(k("search ads", "broken"), k("core search ad growth", "broken"))["kill_criteria"]
    assert not field_scores(k("search ads", "at_risk"), k("search ads", "broken"))["kill_criteria"]


def test_default_fields_are_what_the_text_left_unset():
    gold = spec(rebalance="weekly", sizing={"max_positions": 15})
    d = default_fields(gold)
    assert "rebalance" not in d and "sizing.max_positions" not in d
    assert {"costs.bps_per_side", "sizing.max_gross", "exit", "fair_value.present"} <= d
    assert "entry" not in d and set(d) < set(FIELDS)


def attempt(case, kind, status, s=None, verify=True, rnd="first"):
    return Attempt(case, kind, verify, rnd, status, spec=s.model_dump(mode="json") if s else None)


def test_score_clarification_inexpressible_and_equivalence():
    g = spec()
    cases = [Case("p1", "precise", "t", gold=g), Case("p2", "precise", "t", gold=g),
             Case("a1", "ambiguous", "t", gold=g, answer="x"), Case("a2", "ambiguous", "t", gold=g, answer="x"),
             Case("i1", "inexpressible", "t")]
    near = spec(entry=[{"metric": "fcf_yield", "op": ">=", "value": 0.06}])
    attempts = [
        attempt("p1", "precise", "compiled", g),                    # exact
        attempt("p2", "precise", "needs_clarification"),            # false ask
        attempt("a1", "ambiguous", "needs_clarification"),          # true ask
        attempt("a1", "ambiguous", "compiled", near, rnd="answered"),
        attempt("a2", "ambiguous", "compiled", g),                  # missed question
        attempt("a2", "ambiguous", "compiled", g, rnd="answered"),
        attempt("i1", "inexpressible", "inexpressible"),
    ]
    asked = []
    def equivalent(p, gold):
        asked.append(p)
        return True
    r = score(cases, attempts, equivalent)["verifier_on"]
    assert (r["clarification"]["precision"], r["clarification"]["recall"]) == (0.5, 0.5)
    assert r["clarification"]["false_asks"] == ["p2"] and r["clarification"]["missed"] == ["a2"]
    assert r["inexpressible"]["rate"] == 1.0
    f = r["fields"]
    assert f["graded_specs"] == 4 and f["compiled"] == 3 and f["exact_spec_rate"] == 0.5
    # only the non-identical compiled spec needed a backtest; the uncompiled one is "different"
    assert asked == [near]
    assert r["backtest_equivalence"]["equivalent"] == 3 and r["backtest_equivalence"]["different"] == 1


def test_score_separates_verifier_settings():
    g = spec()
    cases = [Case("p1", "precise", "t", gold=g)]
    r = score(cases, [attempt("p1", "precise", "compiled", g, verify=True),
                      attempt("p1", "precise", "failed", verify=False)])
    assert r["verifier_on"]["fields"]["exact_spec_rate"] == 1.0
    assert r["verifier_off"]["fields"]["exact_spec_rate"] == 0.0
    assert r["verifier_on"]["backtest_equivalence"]["equivalent"] == 1
    assert discordant(r) == {"on_only": 1, "off_only": 0, "both": 0, "neither": 0}
    meta = {"provider": "fake", "model": "m", "run_id": "r", "n_cases": 1, "cases_hash": "h", "llm_calls": 0,
            "input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0}
    md = render(r, meta)
    assert "on right / off wrong: 1" in md and "| exact spec | 100.0% | 0.0% |" in md


def test_event_specs_are_not_backtest_tested():
    ev = spec(kill_criteria=[{"id": "e", "description": "d", "action": "review",
                              "when": {"topic": "search ads", "label": "broken", "within_days": 90}}])
    assert make_equivalence()(ev, spec()) is None   # returns before touching the database


class ScriptedLLM:
    def __init__(self, script):
        self.script, self.calls, self.users = list(script), [], []

    def ask(self, *, agent, system, user, schema):
        want, out = self.script.pop(0)
        assert want == agent
        self.calls.append(agent)
        self.users.append(user)
        return out


def test_ambiguous_case_is_answered_with_the_scripted_reply():
    w = {"name": "x", "universe": {"kind": "sp500", "tickers": [], "membership": "historical"},
         "rebalance": "monthly", "exit": [], "kill_criteria": [], "fair_value": None, "sizing": None,
         "bps_per_side": 10,
         "entry": [{"kind": "metric", "metric": "pe_ttm", "op": "<", "value": 15, "for_quarters": None,
                    "topic": None, "label": None, "within_days": None}]}
    q = ClarifierOut(needs_clarification=True, question="What P/E counts as cheap?", ambiguities=[])
    llm = ScriptedLLM([
        ("clarifier", q),
        ("clarifier", ClarifierOut(needs_clarification=False, question=None, ambiguities=[])),
        ("drafter", DrafterOut(status="spec", spec=WireStrategy.model_validate(w), reason=None, assumptions=[])),
        ("verifier", VerifierOut(back_translation="...", discrepancies=[])),
    ])
    case = Case("a", "ambiguous", "Buy cheap stocks.", gold=spec(), answer="P/E under 15")
    first, answered = run_case(case, llm, verify=True)
    assert (first.round, first.status, first.question) == ("first", "needs_clarification", q.question)
    assert (answered.round, answered.status) == ("answered", "compiled")
    assert "Q: What P/E counts as cheap?\nA: P/E under 15" in llm.users[1]
    assert answered.llm_calls == 3 and not llm.script
