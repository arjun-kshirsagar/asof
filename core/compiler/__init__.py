"""Plain English -> Strategy, with three agents.

    result = compile_strategy("Own S&P 500 names with FCF yield above 6% ...", llm=AnthropicLLM())
    result.status  # "compiled" | "needs_clarification" | "inexpressible" | "failed"

Pipeline:
  1. clarifier  Is the text precise enough? If not, return its question (no spec).
  2. drafter    Text (+ clarifications) -> WireStrategy -> Strategy. Spec validation
                errors go back to the drafter (up to max_drafts attempts in total).
  3. verifier   Back-translates the spec to English and lists discrepancies.
                "mismatch" -> back to the drafter with the discrepancies.
                A "spec_adds" finding (mismatch or ambiguous) on a field that still
                holds its documented default is the verifier flagging a default the
                text was silent on; code drops it and records it in the trace.
                "ambiguous" -> the clarifier turns them into a question for the user.
     verify=False skips this step (for the eval's with/without comparison).

The result is a proposal: a human confirms the spec before it is used (README rule 2).
Answer a question by calling again with clarifications=[(question, answer), ...].
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from core.compiler.llm import LLM, LLMError, LLMUsageLimit
from core.compiler.prompts import CLARIFIER, DRAFTER, REFERENCE, VERIFIER
from core.compiler.wire import WireStrategy, from_strategy, to_strategy
from core.spec import Strategy


class _O(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Ambiguity(_O):
    field: str
    why: str


class ClarifierOut(_O):
    needs_clarification: bool
    question: str | None
    ambiguities: list[Ambiguity]


class DrafterOut(_O):
    status: Literal["spec", "inexpressible"]
    spec: WireStrategy | None
    reason: str | None
    assumptions: list[str]


class Discrepancy(_O):
    field: str
    kind: Literal["mismatch", "ambiguous"]
    # spec_adds: the spec has something the text doesn't say. spec_differs: the spec
    # misses or changes something the text says.
    about: Literal["spec_adds", "spec_differs"]
    detail: str


def holds_default(spec: Strategy, path: str) -> bool:
    """True if the field at `path` (e.g. "sizing.max_positions") exists in the spec and
    still has its model default. Unknown paths and list items are never defaults."""
    parts = [p for p in re.split(r"[.\[\]]+", path.strip()) if p]
    if not parts:
        return False
    obj: object = spec
    parent, name = None, None
    for part in parts:
        if not isinstance(obj, BaseModel) or part not in type(obj).model_fields:
            return False
        parent, name = obj, part
        obj = getattr(obj, part)
    f = type(parent).model_fields[name]
    if f.is_required():
        return False
    default = f.default_factory() if f.default_factory is not None else f.default
    return obj == default


class VerifierOut(_O):
    back_translation: str
    discrepancies: list[Discrepancy]


Status = Literal["compiled", "needs_clarification", "inexpressible", "failed"]


@dataclass
class CompileResult:
    status: Status
    spec: Strategy | None = None
    question: str | None = None
    reason: str | None = None
    assumptions: list[str] = field(default_factory=list)
    back_translation: str | None = None
    discrepancies: list[Discrepancy] = field(default_factory=list)
    trace: list[dict] = field(default_factory=list)  # one entry per agent step

    @property
    def drafts(self) -> int:
        return sum(1 for t in self.trace if t["agent"] == "drafter")


def _strategy_block(english: str, clarifications: list[tuple[str, str]]) -> str:
    out = f"<strategy>\n{english.strip()}\n</strategy>"
    if clarifications:
        qa = "\n".join(f"Q: {q}\nA: {a}" for q, a in clarifications)
        out += f"\n<clarifications>\n{qa}\n</clarifications>"
    return out


def compile_strategy(
    english: str,
    *,
    llm: LLM,
    clarifications: list[tuple[str, str]] | None = None,
    verify: bool = True,
    max_drafts: int = 3,
    ask_clarifier: bool = True,
) -> CompileResult:
    clarifications = clarifications or []
    text = _strategy_block(english, clarifications)
    res = CompileResult(status="failed")

    def clarify(extra: str = "") -> ClarifierOut:
        out = llm.ask(agent="clarifier", system=[REFERENCE, CLARIFIER], user=text + extra, schema=ClarifierOut)
        res.trace.append({"agent": "clarifier", "needs_clarification": out.needs_clarification,
                          "question": out.question})
        return out

    try:
        if ask_clarifier:
            c = clarify()
            if c.needs_clarification and c.question:
                res.status, res.question = "needs_clarification", c.question
                return res

        feedback = ""
        while res.drafts < max_drafts:
            d = llm.ask(agent="drafter", system=[REFERENCE, DRAFTER], user=text + feedback, schema=DrafterOut)
            step = {"agent": "drafter", "status": d.status}
            res.trace.append(step)
            res.assumptions = d.assumptions
            if d.status == "inexpressible" or d.spec is None:
                res.status, res.reason = "inexpressible", d.reason or "drafter returned no spec"
                return res
            try:
                spec = to_strategy(d.spec, english)
            except ValidationError as e:
                errors = "; ".join(f"{'.'.join(map(str, err['loc']))}: {err['msg']}" for err in e.errors())
                step["validation_errors"] = errors
                feedback = (f"\n<previous_draft>\n{d.spec.model_dump_json()}\n</previous_draft>"
                            f"\n<validation_errors>\n{errors}\n</validation_errors>")
                continue
            res.spec = spec
            if not verify:
                res.status = "compiled"
                return res

            v = llm.ask(agent="verifier", system=[REFERENCE, VERIFIER],
                        user=f"{text}\n<spec>\n{json.dumps(from_strategy(spec), indent=1)}\n</spec>",
                        schema=VerifierOut)
            res.back_translation, res.discrepancies = v.back_translation, v.discrepancies
            res.trace.append({"agent": "verifier", "discrepancies": [x.model_dump() for x in v.discrepancies]})
            # A "spec_adds" finding on a field still at its documented default is the verifier
            # flagging a default the text was silent on: dropped, whether called a
            # mismatch or an ambiguity. Findings about what the text says still count.
            dropped = [x for x in v.discrepancies if x.about == "spec_adds" and holds_default(spec, x.field)]
            ambiguous = [x for x in v.discrepancies if x.kind == "ambiguous" and x not in dropped]
            mismatches = [x for x in v.discrepancies if x.kind == "mismatch" and x not in dropped]
            if dropped:
                res.trace[-1]["ignored_default_mismatches"] = [x.field for x in dropped]
                res.discrepancies = [x for x in v.discrepancies if x not in dropped]
            if ambiguous:
                listed = "\n".join(f"- {x.field}: {x.detail}" for x in ambiguous)
                c = clarify(f"\n<verifier_found_ambiguities>\n{listed}\n</verifier_found_ambiguities>")
                res.status = "needs_clarification"
                res.question = c.question or "The strategy is ambiguous:\n" + listed
                return res
            if not mismatches:
                res.status = "compiled"
                return res
            listed = "\n".join(f"- {x.field}: {x.detail}" for x in mismatches)
            feedback = (f"\n<previous_draft>\n{d.spec.model_dump_json()}\n</previous_draft>"
                        f"\n<verifier_mismatches>\n{listed}\n</verifier_mismatches>")

        res.status = "failed"
        res.reason = f"no faithful, valid spec after {max_drafts} drafts"
        return res
    except LLMUsageLimit:
        raise  # quota, not a compile result: the caller should stop
    except LLMError as e:
        res.status, res.reason = "failed", str(e)
        return res
