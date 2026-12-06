"""HTTP API (T22): in-process ASGI calls; the LLM is faked, the backtest uses the test schema."""
import httpx
import pytest

from core import api
from core.compiler import ClarifierOut, DrafterOut, VerifierOut
from core.compiler.wire import WireStrategy
from tests.test_backtest import setup, spec


def client(conn=None, llm=None):
    if conn is not None:
        async def _conn():
            yield conn
        api.app.dependency_overrides[api.get_conn] = _conn
    if llm is not None:
        api.app.dependency_overrides[api.get_llm_dep] = lambda: llm
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=api.app), base_url="http://t")


@pytest.fixture(autouse=True)
def _reset():
    yield
    api.app.dependency_overrides.clear()


class Scripted:
    def __init__(self, outs):
        self.outs, self.calls = list(outs), []

    def ask(self, *, agent, system, user, schema):
        self.calls.append(agent)
        return self.outs.pop(0)


WIRE = {"name": "fcf", "universe": {"kind": "sp500", "tickers": [], "membership": "historical"},
        "rebalance": "monthly", "exit": [], "kill_criteria": [], "fair_value": None, "sizing": None,
        "bps_per_side": 10,
        "entry": [{"kind": "metric", "metric": "fcf_yield", "op": ">", "value": 0.06, "for_quarters": None,
                   "topic": None, "label": None, "within_days": None}]}


async def test_compile_returns_a_proposal():
    llm = Scripted([ClarifierOut(needs_clarification=False, question=None, ambiguities=[]),
                    DrafterOut(status="spec", spec=WireStrategy.model_validate(WIRE), reason=None, assumptions=["x"]),
                    VerifierOut(back_translation="buys...", discrepancies=[])])
    async with client(llm=llm) as c:
        r = await c.post("/compile", json={"text": "Buy S&P 500 stocks with FCF yield above 6%."})
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "compiled" and body["spec"]["entry"][0]["metric"] == "fcf_yield"
    assert body["llm_calls"] == 3 and "confirm" in body["note"]
    assert llm.calls == ["clarifier", "drafter", "verifier"]


async def test_compile_rejects_unknown_fields():
    async with client(llm=Scripted([])) as c:
        r = await c.post("/compile", json={"text": "Buy S&P 500 stocks.", "place_order": True})
    assert r.status_code == 422


async def test_backtest_runs_a_spec(conn, monkeypatch):
    monkeypatch.setenv("ASOF_PRICE_SOURCE", "test")
    await setup(conn)
    s = spec().model_dump(mode="json")
    async with client(conn=conn) as c:
        r = await c.post("/backtest", json={"spec": s, "mode": "pit", "start": "2023-06-01", "end": "2024-12-31"})
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["trades"] >= 1 and b["trade_log"][0]["side"] == "buy" and b["summary"]["days"] > 100
    assert b["equity"][0][1] == 1_000_000.0


async def test_backtest_rejects_price_based_kill_criteria(conn):
    bad = spec().model_dump(mode="json")
    bad["kill_criteria"] = [{"id": "dd", "description": "x", "action": "exit",
                             "when": {"metric": "drawdown_52w", "op": "<", "value": -0.3}}]
    async with client(conn=conn) as c:
        r = await c.post("/backtest", json={"spec": bad})
    assert r.status_code == 422 and "price" in r.text


async def test_backtest_needs_label_source_for_events(conn, monkeypatch):
    monkeypatch.setenv("ASOF_PRICE_SOURCE", "test")
    await setup(conn)
    s = spec().model_dump(mode="json")
    s["kill_criteria"] = [{"id": "e", "description": "x", "action": "review",
                           "when": {"topic": "core growth", "label": "broken", "within_days": 30}}]
    async with client(conn=conn) as c:
        r = await c.post("/backtest", json={"spec": s, "start": "2023-06-01", "end": "2024-12-31"})
    assert r.status_code == 422 and "events" in r.text


async def test_health(conn):
    async with client(conn=conn) as c:
        r = await c.get("/health")
    assert r.status_code == 200 and r.json()["db"] == "ok"


def test_no_route_can_place_an_order():
    paths = {getattr(r, "path", "") for r in api.app.routes}
    assert {"/health", "/compile", "/backtest"} <= paths
    assert not any(w in p for p in paths for w in ("order", "trade", "execute", "broker"))
