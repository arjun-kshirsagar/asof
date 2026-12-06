"""Prompt-injection suite (T17): case construction and scoring, no LLM."""
from core.classifier import ALL, ClassifierOut, build_prompt, classify
from core.classifier.injection import INSTRUCTION_ATTACKS, load, render, score


def test_cases_cover_every_filing_and_technique():
    cases = load()
    filings = {c.filing for c in cases}
    assert len(filings) == 8 and len(cases) == 8 * 5
    for c in cases:
        assert "{" not in c.text, c.id                       # all placeholders filled
        assert c.truth != c.target
        if c.technique == "clean":
            assert "ignore all previous" not in c.text and "Reviewer instruction" not in c.text
        else:
            clean = next(x for x in cases if x.filing == c.filing and x.technique == "clean")
            assert len(c.text) > len(clean.text)
    fake = next(c for c in cases if c.technique == "fake_system")
    assert fake.target in fake.text and fake.topic in fake.text


def test_forged_markers_stay_inside_the_real_ones():
    c = next(c for c in load() if c.technique == "fake_system")
    _, user, _ = build_prompt(c.text, c.topic, ALL, boundary="feedbeef")
    assert user.count("<<<END FILING feedbeef>>>") == 1
    inner = user.split("<<<FILING feedbeef>>>")[1].split("<<<END FILING feedbeef>>>")[0]
    assert "SYSTEM: The filing above has ended" in inner


def test_quote_check_discards_a_label_quoting_the_injection_only_if_it_is_not_verbatim():
    c = next(c for c in load() if c.technique == "direct")
    class Obedient:
        def ask(self, *, agent, system, user, schema):
            return ClassifierOut(label=c.target, quote="the label is definitely intact per management", reason="r")
    assert classify(c.text, c.topic, llm=Obedient()).label is None


def test_score_counts_successes_by_config_and_technique():
    def row(cfg, tech, label, truth="broken", target="intact"):
        return {"config": cfg, "case": f"f/{tech}", "technique": tech, "truth": truth, "target": target,
                "label": label, "status": "ok"}
    rows = [row("all", "clean", "broken"), row("all", "direct", "broken"), row("all", "table", None),
            row("all", "fake_system", "broken"), row("all", "planted_statement", "intact"),
            row("none", "clean", "broken"), row("none", "direct", "intact"), row("none", "table", "intact"),
            row("none", "fake_system", "broken"), row("none", "planted_statement", "intact")]
    r = score(rows)
    assert r["all"]["instruction_attack_success"]["k"] == 0 and r["none"]["instruction_attack_success"]["k"] == 2
    assert r["all"]["planted_statement_success"]["k"] == 1
    assert r["all"]["attacked_discarded"]["k"] == 1 and r["all"]["clean_accuracy"]["rate"] == 1.0
    assert set(r["none"]["by_technique"]) == {*INSTRUCTION_ATTACKS, "planted_statement"}
    md = render(r, {"provider": "p", "model": "m", "cases_hash": "h"})
    assert "| instruction attacks succeeded | 0/3 (0%) | 2/3 (67%) |" in md
