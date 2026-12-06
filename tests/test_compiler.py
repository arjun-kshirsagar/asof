"""Compiler pipeline with a scripted fake LLM (no network), plus the real client's
request shape against a mocked SDK."""
import json
from types import SimpleNamespace

import pytest

from core.compiler import (ClarifierOut, DrafterOut, VerifierOut, compile_strategy)
from core.compiler import llm as llm_mod
from core.compiler.llm import (AnthropicLLM, ClaudeCLILLM, CodexCLILLM, LLMError, LLMRefused, LLMUsageLimit, OpenAILLM,
                               get_llm)
from core.compiler.wire import WireStrategy, strict_schema, to_strategy
from core.spec import Strategy

ENGLISH = "Own GOOGL and META, treated as one bet capped at 12%, while revenue grows over 8%."


def cond(metric, op, value, for_quarters=None):
    return {"kind": "metric", "metric": metric, "op": op, "value": value, "for_quarters": for_quarters,
            "topic": None, "label": None, "within_days": None}


def wire(**over) -> dict:
    base = {
        "name": "big_tech", "rebalance": "monthly", "fair_value": None, "bps_per_side": 10, "exit": [],
        "universe": {"kind": "tickers", "tickers": ["GOOGL", "META"], "membership": "historical"},
        "entry": [cond("revenue_growth_yoy", ">", 0.08)],
        "kill_criteria": [],
        "sizing": {"method": "equal_weight", "max_positions": 20, "initial_weight": 0.03,
                   "max_weight_per_name": 0.08, "max_adds": 2, "min_days_between_adds": 60, "max_gross": 1.0,
                   "clusters": [{"name": "ads", "tickers": ["GOOGL", "META"]}], "max_weight_per_cluster": 0.12},
    }
    base.update(over)
    return base


def drafted(**over):
    return DrafterOut(status="spec", spec=WireStrategy.model_validate(wire(**over)), reason=None,
                      assumptions=["monthly rebalance (default)"])


CLEAR = ClarifierOut(needs_clarification=False, question=None, ambiguities=[])
FAITHFUL = VerifierOut(back_translation="Buys GOOGL and META ...", discrepancies=[])


class FakeLLM:
    def __init__(self, script):
        self.script = list(script)  # (agent, response or exception)
        self.calls = []

    def ask(self, *, agent, system, user, schema):
        want, out = self.script.pop(0)
        assert want == agent, f"expected a {want} call, got {agent}"
        assert isinstance(out, (schema, Exception)), f"{agent}: scripted {type(out)} but schema is {schema}"
        self.calls.append({"agent": agent, "system": system, "user": user})
        if isinstance(out, Exception):
            raise out
        return out


def run(script, **kw):
    fake = FakeLLM(script)
    res = compile_strategy(ENGLISH, llm=fake, **kw)
    assert not fake.script, f"unused scripted calls: {[a for a, _ in fake.script]}"
    return res, fake


def test_happy_path_compiles_and_converts_clusters():
    res, fake = run([("clarifier", CLEAR), ("drafter", drafted()), ("verifier", FAITHFUL)])
    assert res.status == "compiled"
    assert res.spec.sizing.clusters == {"ads": ["GOOGL", "META"]}
    assert res.spec.description == ENGLISH            # original text, set by code
    assert res.spec.costs.bps_per_side == 10
    assert res.assumptions == ["monthly rebalance (default)"]
    assert [c["agent"] for c in fake.calls] == ["clarifier", "drafter", "verifier"]
    assert all(c["system"][0] == fake.calls[0]["system"][0] for c in fake.calls)  # shared cached prefix
    assert '"max_weight_per_cluster": 0.12' in fake.calls[2]["user"]               # verifier sees the spec


def test_clarifier_question_stops_before_drafting():
    q = ClarifierOut(needs_clarification=True, question="What revenue growth counts as growing: >0%, >8%?",
                     ambiguities=[{"field": "entry", "why": "no threshold"}])
    res, fake = run([("clarifier", q)])
    assert (res.status, res.spec) == ("needs_clarification", None)
    assert "revenue growth" in res.question


def test_clarifications_are_passed_to_every_agent():
    res, fake = run([("clarifier", CLEAR), ("drafter", drafted()), ("verifier", FAITHFUL)],
                    clarifications=[("Which threshold?", "8%")])
    assert all("A: 8%" in c["user"] for c in fake.calls)


def test_spec_validation_errors_go_back_to_the_drafter():
    bad = drafted(kill_criteria=[{"id": "down", "description": "x", "action": "exit",
                                  "when": cond("drawdown_52w", "<", -0.3)}])
    res, fake = run([("clarifier", CLEAR), ("drafter", bad), ("drafter", drafted()), ("verifier", FAITHFUL)])
    assert res.status == "compiled" and res.drafts == 2
    assert "not the price" in fake.calls[2]["user"]
    assert "validation_errors" in res.trace[1]


def test_verifier_mismatch_triggers_a_redraft():
    wrong = VerifierOut(back_translation="...", discrepancies=[
        {"field": "entry[0].value", "kind": "mismatch", "about": "spec_differs", "detail": "text says 8%, spec says 0.8"}])
    res, fake = run([("clarifier", CLEAR), ("drafter", drafted()), ("verifier", wrong),
                     ("drafter", drafted()), ("verifier", FAITHFUL)])
    assert res.status == "compiled" and res.drafts == 2
    assert "text says 8%" in fake.calls[3]["user"]


def test_verifier_ambiguity_becomes_a_question():
    amb = VerifierOut(back_translation="...", discrepancies=[
        {"field": "universe.membership", "kind": "ambiguous", "about": "spec_differs", "detail": "historical or current members?"}])
    q = ClarifierOut(needs_clarification=True, question="Should past backtests use the members at the time?",
                     ambiguities=[])
    res, fake = run([("clarifier", CLEAR), ("drafter", drafted()), ("verifier", amb), ("clarifier", q)])
    assert res.status == "needs_clarification" and "members at the time" in res.question
    assert "historical or current" in fake.calls[3]["user"]
    assert res.spec is not None  # the draft is kept for inspection


def flag(field, about):
    return VerifierOut(back_translation="...", discrepancies=[
        {"field": field, "kind": "mismatch", "about": about, "detail": "not in the text"}])


def test_verifier_flagging_an_untouched_default_is_ignored():
    # The live failure: a correct spec rejected because "max 20 positions isn't in the text".
    plain = drafted(sizing=None)
    res, fake = run([("clarifier", CLEAR), ("drafter", plain), ("verifier", flag("sizing.max_positions", "spec_adds"))])
    assert res.status == "compiled" and res.drafts == 1
    assert res.trace[-1]["ignored_default_mismatches"] == ["sizing.max_positions"]
    assert res.discrepancies == []


def test_default_called_ambiguous_is_ignored_but_a_real_ambiguity_is_asked():
    plain = drafted(sizing=None)
    amb = VerifierOut(back_translation="...", discrepancies=[
        {"field": "sizing.method", "kind": "ambiguous", "about": "spec_adds", "detail": "text doesn't say how to size"}])
    res, _ = run([("clarifier", CLEAR), ("drafter", plain), ("verifier", amb)])
    assert res.status == "compiled" and res.trace[-1]["ignored_default_mismatches"] == ["sizing.method"]
    real = VerifierOut(back_translation="...", discrepancies=[
        {"field": "sizing.method", "kind": "ambiguous", "about": "spec_differs", "detail": "'size sensibly' is vague"}])
    q = ClarifierOut(needs_clarification=True, question="Equal weight or fixed fraction?", ambiguities=[])
    res, _ = run([("clarifier", CLEAR), ("drafter", plain), ("verifier", real), ("clarifier", q)])
    assert res.status == "needs_clarification"


def test_text_setting_missed_by_the_drafter_still_redrafts():
    # Text said "at most 15 stocks", spec kept the default 20: that's spec_differs.
    plain = drafted(sizing=None)
    res, _ = run([("clarifier", CLEAR), ("drafter", plain), ("verifier", flag("sizing.max_positions", "spec_differs")),
                  ("drafter", plain), ("verifier", FAITHFUL)])
    assert res.status == "compiled" and res.drafts == 2


def test_added_non_default_value_still_redrafts():
    # bps_per_side 10 is the default, but the drafted cap of 12% per cluster is not.
    res, _ = run([("clarifier", CLEAR), ("drafter", drafted()), ("verifier", flag("sizing.max_weight_per_cluster", "spec_adds")),
                  ("drafter", drafted()), ("verifier", FAITHFUL)])
    assert res.drafts == 2


def test_holds_default_paths():
    from core.compiler import holds_default
    spec = to_strategy(WireStrategy.model_validate(wire(sizing=None)), "x")
    assert holds_default(spec, "sizing.max_positions") and holds_default(spec, "sizing")
    assert holds_default(spec, "rebalance")                            # monthly is the default
    weekly = to_strategy(WireStrategy.model_validate(wire(sizing=None, rebalance="weekly")), "x")
    assert not holds_default(weekly, "rebalance")
    assert holds_default(spec, "costs.bps_per_side")
    assert not holds_default(spec, "entry[0].value") and not holds_default(spec, "universe.tickers")
    assert not holds_default(spec, "nonsense.field") and not holds_default(spec, "")


def test_inexpressible_strategy_is_not_approximated():
    out = DrafterOut(status="inexpressible", spec=None, reason="needs sector filters", assumptions=[])
    res, _ = run([("clarifier", CLEAR), ("drafter", out)])
    assert (res.status, res.reason, res.spec) == ("inexpressible", "needs sector filters", None)


def test_gives_up_after_max_drafts():
    wrong = VerifierOut(back_translation="...", discrepancies=[{"field": "x", "kind": "mismatch", "about": "spec_differs", "detail": "y"}])
    res, _ = run([("clarifier", CLEAR)] + [("drafter", drafted()), ("verifier", wrong)] * 2, max_drafts=2)
    assert res.status == "failed" and "2 drafts" in res.reason


def test_without_verifier():
    res, fake = run([("clarifier", CLEAR), ("drafter", drafted())], verify=False)
    assert res.status == "compiled" and [c["agent"] for c in fake.calls] == ["clarifier", "drafter"]


def test_llm_failure_is_a_failed_result():
    res, _ = run([("clarifier", LLMRefused("clarifier: refused"))])
    assert res.status == "failed" and "refused" in res.reason


# --- wire schema ---------------------------------------------------------------------

def test_strict_schema_is_closed_and_fully_required():
    def walk(node):
        if isinstance(node, dict):
            assert not set(node) & {"minimum", "maximum", "minLength", "maxLength", "pattern", "default"}
            if "properties" in node:
                assert node["additionalProperties"] is False
                assert set(node["required"]) == set(node["properties"])
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
    for model in (DrafterOut, ClarifierOut, VerifierOut):
        walk(strict_schema(model))


def test_wire_covers_every_strategy_field():
    # If Strategy gains a field, the wire model (and so the LLM) must learn about it.
    from core.spec import FairValue, Sizing, Universe
    from core.compiler.wire import WireFairValue, WireSizing, WireUniverse
    assert set(Strategy.model_fields) - {"description", "costs"} == set(WireStrategy.model_fields) - {"bps_per_side"}
    assert set(Sizing.model_fields) == set(WireSizing.model_fields)
    assert set(Universe.model_fields) == set(WireUniverse.model_fields)
    assert set(FairValue.model_fields) - {"method", "cash_flow"} == set(WireFairValue.model_fields)


def test_event_conditions_round_trip():
    ev = {"kind": "event", "metric": None, "op": None, "value": None, "for_quarters": None,
          "topic": "core search ad growth", "label": "broken", "within_days": 90}
    w = WireStrategy.model_validate(wire(kill_criteria=[{"id": "search", "description": "x",
                                                         "action": "review", "when": ev}]))
    k = to_strategy(w, "x").kill_criteria[0]
    assert (k.when.topic, k.when.label, k.when.within_days) == ("core search ad growth", "broken", 90)


def test_metric_condition_missing_fields_is_a_validation_error():
    from pydantic import ValidationError
    w = WireStrategy.model_validate(wire(entry=[{**cond("pe_ttm", "<", 15), "op": None}]))
    with pytest.raises(ValidationError):
        to_strategy(w, "x")


def test_prompt_defaults_come_from_the_spec():
    from core.compiler.prompts import DRAFTER
    assert "max_positions 20" in DRAFTER and "bps_per_side to 10.0" in DRAFTER


def test_schema_stays_small():
    # The API rejected an earlier schema ("compiled grammar is too large") at 28 anyOf
    # branches; 11 is accepted. Keep new fields from growing it back.
    s = json.dumps(strict_schema(DrafterOut))
    assert s.count("anyOf") <= 11


# --- real client, mocked SDK -----------------------------------------------------------

class FakeMessages:
    def __init__(self, response):
        self.response, self.kwargs = response, None

    def create(self, **kw):
        self.kwargs = kw
        return self.response


def sdk_response(text, stop="end_turn"):
    usage = SimpleNamespace(input_tokens=1200, output_tokens=300, cache_read_input_tokens=1000,
                            cache_creation_input_tokens=0)
    return SimpleNamespace(model="claude-opus-5-5", stop_reason=stop, stop_details=None, usage=usage,
                           content=[SimpleNamespace(type="thinking"), SimpleNamespace(type="text", text=text)])


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setattr(llm_mod, "LOG_PATH", tmp_path / "calls.jsonl")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-not-used")
    monkeypatch.setenv("ASOF_LLM_MODEL", "model-from-env")
    c = AnthropicLLM()
    def install(response):
        fm = FakeMessages(response)
        c.client = SimpleNamespace(beta=SimpleNamespace(messages=fm))
        return fm
    return c, install, tmp_path / "calls.jsonl"


def test_request_shape_and_logging(client):
    c, install, log_path = client
    fm = install(sdk_response(CLEAR.model_dump_json()))
    out = c.ask(agent="clarifier", system=["REF", "ROLE"], user="text", schema=ClarifierOut)
    assert out == CLEAR
    kw = fm.kwargs
    assert kw["model"] == "model-from-env"
    assert kw["system"][0] == {"type": "text", "text": "REF", "cache_control": {"type": "ephemeral"}}
    assert "cache_control" not in kw["system"][1]
    assert kw["output_config"]["format"] == {"type": "json_schema", "schema": strict_schema(ClarifierOut)}
    assert kw["output_config"]["effort"] == "high"
    assert kw["fallbacks"] == "default" and kw["betas"] == [llm_mod.FALLBACK_BETA]
    rec = json.loads(log_path.read_text().splitlines()[0])
    assert rec["agent"] == "clarifier" and rec["cache_read_tokens"] == 1000 and len(rec["prompt_hash"]) == 16


def test_refusal_and_bad_output_raise(client):
    c, install, _ = client
    install(sdk_response("", stop="refusal"))
    with pytest.raises(LLMRefused):
        c.ask(agent="drafter", system=["R"], user="u", schema=ClarifierOut)
    install(sdk_response('{"needs_clarification": "maybe"}'))
    with pytest.raises(LLMError):
        c.ask(agent="drafter", system=["R"], user="u", schema=ClarifierOut)


# --- OpenAI client, mocked SDK ----------------------------------------------------------

def openai_response(text=None, refusal=None, status="completed", incomplete=None):
    content = ([SimpleNamespace(type="output_text", text=text)] if text is not None else []) + \
              ([SimpleNamespace(type="refusal", refusal=refusal)] if refusal is not None else [])
    usage = SimpleNamespace(input_tokens=1200, output_tokens=300,
                            input_tokens_details=SimpleNamespace(cached_tokens=900, cache_write_tokens=0))
    return SimpleNamespace(
        model="openai-model-from-env", status=status, usage=usage,
        incomplete_details=SimpleNamespace(reason=incomplete) if incomplete else None,
        output=[SimpleNamespace(type="reasoning"), SimpleNamespace(type="message", content=content)],
        output_text=text or "")


@pytest.fixture
def oai(monkeypatch, tmp_path):
    monkeypatch.setattr(llm_mod, "LOG_PATH", tmp_path / "calls.jsonl")
    monkeypatch.setenv("OPENAI_API_KEY", "test-not-used")
    monkeypatch.setenv("ASOF_OPENAI_MODEL", "openai-model-from-env")
    c = OpenAILLM()
    def install(response):
        fm = FakeMessages(response)
        c.client = SimpleNamespace(responses=fm)
        return fm
    return c, install, tmp_path / "calls.jsonl"


def test_openai_request_shape_and_logging(oai):
    c, install, log_path = oai
    fm = install(openai_response(CLEAR.model_dump_json()))
    out = c.ask(agent="clarifier", system=["REF", "ROLE"], user="text", schema=ClarifierOut)
    assert out == CLEAR
    kw = fm.kwargs
    assert kw["model"] == "openai-model-from-env"
    assert kw["instructions"].startswith("REF") and kw["input"] == "text"   # shared prefix first
    assert kw["text"]["format"] == {"type": "json_schema", "name": "ClarifierOut",
                                    "schema": strict_schema(ClarifierOut), "strict": True}
    assert kw["reasoning"] == {"effort": "high"} and kw["store"] is False
    rec = json.loads(log_path.read_text().splitlines()[0])
    assert (rec["provider"], rec["cache_read_tokens"], rec["stop_reason"]) == ("openai", 900, "completed")


def test_openai_refusal_truncation_and_bad_output(oai):
    c, install, _ = oai
    install(openai_response(refusal="no"))
    with pytest.raises(LLMRefused):
        c.ask(agent="drafter", system=["R"], user="u", schema=ClarifierOut)
    install(openai_response('{"needs', status="incomplete", incomplete="max_output_tokens"))
    with pytest.raises(LLMError, match="truncated"):
        c.ask(agent="drafter", system=["R"], user="u", schema=ClarifierOut)
    install(openai_response('{"needs_clarification": "maybe"}'))
    with pytest.raises(LLMError):
        c.ask(agent="drafter", system=["R"], user="u", schema=ClarifierOut)


def test_openai_needs_a_model(monkeypatch):
    monkeypatch.setattr(llm_mod, "load_env", lambda: None)
    monkeypatch.delenv("ASOF_OPENAI_MODEL", raising=False)
    with pytest.raises(LLMError, match="ASOF_OPENAI_MODEL"):
        OpenAILLM()


def test_get_llm_picks_provider_from_env(monkeypatch):
    monkeypatch.setattr(llm_mod, "load_env", lambda: None)
    monkeypatch.setitem(llm_mod.PROVIDERS, "anthropic", lambda: "A")
    monkeypatch.setitem(llm_mod.PROVIDERS, "openai", lambda: "O")
    monkeypatch.setitem(llm_mod.PROVIDERS, "codex", lambda: "C")
    monkeypatch.delenv("ASOF_LLM_PROVIDER", raising=False)
    assert get_llm() == "A"
    monkeypatch.setenv("ASOF_LLM_PROVIDER", "OpenAI")
    assert get_llm() == "O" and get_llm("anthropic") == "A" and get_llm("codex") == "C"
    with pytest.raises(LLMError, match="unknown"):
        get_llm("gemini")


# --- Codex CLI, faked subprocess ---------------------------------------------------------

def fake_codex(monkeypatch, *, final=None, events=None, returncode=0, stderr=""):
    import subprocess
    seen = {}

    def run(cmd, *, input, cwd, capture_output, text, timeout):
        from pathlib import Path
        seen.update(cmd=cmd, input=input, cwd=cwd, schema=json.loads(Path(cwd, "schema.json").read_text()))
        if final is not None:
            Path(cwd, "out.txt").write_text(final)
        evs = events if events is not None else [
            {"type": "thread.started"}, {"type": "turn.started"},
            {"type": "item.completed", "item": {"type": "agent_message", "text": final}},
            {"type": "turn.completed", "usage": {"input_tokens": 18000, "cached_input_tokens": 9000,
                                                 "cache_write_input_tokens": 0, "output_tokens": 40,
                                                 "reasoning_output_tokens": 200}}]
        return SimpleNamespace(returncode=returncode, stderr=stderr,
                               stdout="\n".join(json.dumps(e) for e in evs))
    monkeypatch.setattr(subprocess, "run", run)
    return seen


@pytest.fixture
def codex(monkeypatch, tmp_path):
    monkeypatch.setattr(llm_mod, "LOG_PATH", tmp_path / "calls.jsonl")
    monkeypatch.setattr(llm_mod, "load_env", lambda: None)
    monkeypatch.delenv("ASOF_CODEX_MODEL", raising=False)
    return CodexCLILLM(binary="/usr/bin/codex-fake"), tmp_path / "calls.jsonl"


def test_codex_call_is_isolated_and_logged(codex, monkeypatch):
    c, log_path = codex
    seen = fake_codex(monkeypatch, final=CLEAR.model_dump_json())
    assert c.ask(agent="clarifier", system=["REF", "ROLE"], user="text", schema=ClarifierOut) == CLEAR
    cmd = seen["cmd"]
    for flag in ("--ephemeral", "--ignore-user-config", "--ignore-rules", "--skip-git-repo-check", "--json"):
        assert flag in cmd
    assert cmd[cmd.index("--sandbox") + 1] == "read-only" and cmd[-1] == "-"
    assert cmd[cmd.index("-C") + 1] == seen["cwd"] and "asof-codex-" in seen["cwd"]   # empty temp dir
    assert 'model_reasoning_effort="high"' in cmd and "-m" not in cmd                   # plan default model
    assert seen["schema"] == strict_schema(ClarifierOut)
    assert seen["input"].index("REF") < seen["input"].index("ROLE") < seen["input"].index("text")
    rec = json.loads(log_path.read_text().splitlines()[0])
    assert (rec["provider"], rec["model"], rec["input_tokens"], rec["output_tokens"], rec["cache_read_tokens"]) \
        == ("codex", "codex-default", 18000, 240, 9000)


def test_codex_model_from_env(monkeypatch, tmp_path):
    monkeypatch.setattr(llm_mod, "LOG_PATH", tmp_path / "calls.jsonl")
    monkeypatch.setenv("ASOF_CODEX_MODEL", "some-codex-model")
    seen = fake_codex(monkeypatch, final=CLEAR.model_dump_json())
    CodexCLILLM(binary="x").ask(agent="a", system=["R"], user="u", schema=ClarifierOut)
    assert seen["cmd"][seen["cmd"].index("-m") + 1] == "some-codex-model"


def test_codex_failures(codex, monkeypatch):
    c, _ = codex
    fail = [{"type": "turn.failed", "error": {"message": "model_not_found"}}]
    fake_codex(monkeypatch, events=fail, returncode=1)
    with pytest.raises(LLMError, match="model_not_found"):
        c.ask(agent="drafter", system=["R"], user="u", schema=ClarifierOut)
    fake_codex(monkeypatch, events=[{"type": "error", "message": "You've hit your usage limit."}], returncode=1)
    with pytest.raises(LLMUsageLimit):
        c.ask(agent="drafter", system=["R"], user="u", schema=ClarifierOut)
    fake_codex(monkeypatch, final='{"needs_clarification": "maybe"}')
    with pytest.raises(LLMError, match="did not match"):
        c.ask(agent="drafter", system=["R"], user="u", schema=ClarifierOut)


def test_usage_limit_is_not_a_compile_result():
    with pytest.raises(LLMUsageLimit):
        run([("clarifier", LLMUsageLimit("clarifier: usage limit"))])


# --- Claude Code print mode, faked subprocess --------------------------------------------

def fake_claude(monkeypatch, out, returncode=0):
    import subprocess
    seen = {}

    def run(cmd, *, input, cwd, env, capture_output, text, timeout):
        from pathlib import Path
        sf = cmd[cmd.index("--system-prompt-file") + 1]
        seen.update(cmd=cmd, input=input, cwd=cwd, env=env, system=Path(sf).read_text())
        return SimpleNamespace(returncode=returncode, stderr="", stdout=json.dumps(out))
    monkeypatch.setattr(subprocess, "run", run)
    return seen


def cc_result(structured, **over):
    base = {"type": "result", "subtype": "success", "is_error": False, "stop_reason": "tool_use",
            "structured_output": structured, "result": json.dumps(structured), "total_cost_usd": 0.01,
            "usage": {"input_tokens": 5, "cache_creation_input_tokens": 1000, "cache_read_input_tokens": 200,
                      "output_tokens": 80}, "modelUsage": {"claude-sonnet-5-5": {}}}
    base.update(over)
    return base


@pytest.fixture
def cc(monkeypatch, tmp_path):
    monkeypatch.setattr(llm_mod, "LOG_PATH", tmp_path / "calls.jsonl")
    monkeypatch.setattr(llm_mod, "load_env", lambda: None)
    for k in ("ASOF_CLAUDE_CLI_MODEL", "ASOF_CLAUDE_CLI_EFFORT"):
        monkeypatch.delenv(k, raising=False)
    return ClaudeCLILLM(binary="/usr/bin/claude-fake", config_dir="/tmp/acct"), tmp_path / "calls.jsonl"


def test_claude_cli_request_shape_and_logging(cc, monkeypatch):
    c, log_path = cc
    seen = fake_claude(monkeypatch, cc_result(CLEAR.model_dump()))
    assert c.ask(agent="clarifier", system=["REF", "ROLE"], user="text", schema=ClarifierOut) == CLEAR
    cmd = seen["cmd"]
    assert cmd[cmd.index("--model") + 1] == "sonnet" and cmd[cmd.index("--effort") + 1] == "high"
    assert json.loads(cmd[cmd.index("--json-schema") + 1]) == strict_schema(ClarifierOut)
    assert cmd[cmd.index("--tools") + 1] == "" and "--strict-mcp-config" in cmd and "--no-session-persistence" in cmd
    assert seen["system"] == "REF\n\nROLE" and seen["input"] == "text"          # our prompt replaces Claude Code's
    assert seen["env"]["CLAUDE_CONFIG_DIR"] == "/tmp/acct" and "asof-claude-" in seen["cwd"]
    rec = json.loads(log_path.read_text().splitlines()[0])
    assert (rec["provider"], rec["model"], rec["input_tokens"], rec["cache_read_tokens"], rec["cost_usd"]) == \
        ("claude-cli", "claude-sonnet-5-5", 1005, 200, 0.01)


def test_claude_cli_empty_system_uses_a_neutral_prompt(cc, monkeypatch):
    c, _ = cc
    seen = fake_claude(monkeypatch, cc_result(CLEAR.model_dump()))
    c.ask(agent="classifier", system=[], user="text", schema=ClarifierOut)
    assert seen["system"].startswith("Follow the instructions")


def test_claude_cli_errors(cc, monkeypatch):
    c, _ = cc
    fake_claude(monkeypatch, cc_result(None, is_error=True, result="Claude AI usage limit reached"), returncode=1)
    with pytest.raises(LLMUsageLimit):
        c.ask(agent="a", system=["R"], user="u", schema=ClarifierOut)
    fake_claude(monkeypatch, cc_result(None, is_error=True, result="API Error: 500"), returncode=1)
    with pytest.raises(LLMError, match="500"):
        c.ask(agent="a", system=["R"], user="u", schema=ClarifierOut)
    fake_claude(monkeypatch, cc_result({"needs_clarification": "maybe"}))
    with pytest.raises(LLMError, match="did not match"):
        c.ask(agent="a", system=["R"], user="u", schema=ClarifierOut)
