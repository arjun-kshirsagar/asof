"""Experiment 2 set-up (no database)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "research"))
import exp2_survivorship as e2  # noqa: E402


def test_specs_are_the_sp500_golds_plus_the_baseline():
    s = dict(e2.specs())
    assert len(s) == 26 and e2.BASELINE in s
    assert all(v.universe.kind == "sp500" for v in s.values())
    b = s[e2.BASELINE]
    assert b.sizing.max_positions == 500 and b.sizing.method == "equal_weight"


def test_only_membership_changes():
    s = dict(e2.specs())["p06_current_members_pb"]
    h = e2.with_membership(s, "historical")
    assert h.universe.membership == "historical" and s.universe.membership == "current"
    assert h.model_dump(exclude={"universe"}) == s.model_dump(exclude={"universe"})
