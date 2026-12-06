"""HTTP API (T22).

    uv run uvicorn core.api:app --port 8000

  GET  /health    database reachable, configured LLM provider
  POST /compile   {"text": ..., "clarifications": [[q, a], ...], "verify": true}
                  -> the compiler's proposal. It is a proposal: a human confirms the spec
                  before it is used (README rule 2). Nothing here trades.
  POST /backtest  {"spec": {...}, "mode": "pit" | "naive", "start": "2016-01-04", "end": "2025-12-31"}
                  -> summary statistics, the equity curve and the trades

Backtests are read-only against Postgres. Specs with event conditions use stored
filing labels (variant/provider/model given in the request), never a live LLM call.
"""
from __future__ import annotations

import os
from contextlib import asynccontextmanager
from datetime import date
from typing import Literal

import asyncpg
from fastapi import Depends, FastAPI, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from core import stats
from core.db import database_url
from core.pit import Mode
from core.spec import Strategy


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CompileIn(_In):
    text: str = Field(..., min_length=10, max_length=4000)
    clarifications: list[tuple[str, str]] = []
    verify: bool = True


class CompileOut(BaseModel):
    status: str
    spec: dict | None
    question: str | None
    reason: str | None
    assumptions: list[str]
    back_translation: str | None
    discrepancies: list[dict]
    llm_calls: int
    note: str = "Proposal only: confirm the spec before using it."


class EventSource(_In):
    variant: str
    provider: str
    model: str


class BacktestIn(_In):
    spec: dict
    mode: Literal["pit", "naive"] = "pit"
    start: date = date(2016, 1, 4)
    end: date = date(2025, 12, 31)
    capital: float = Field(1_000_000.0, gt=0)
    events: EventSource | None = None


class BacktestOut(BaseModel):
    spec: str
    mode: str
    summary: dict[str, float] | None
    trades: int
    equity: list[tuple[date, float]]
    trade_log: list[dict]
    notes: dict[str, int]


_state: dict = {}


@asynccontextmanager
async def lifespan(app: FastAPI):
    _state["pool"] = await asyncpg.create_pool(database_url(), min_size=1, max_size=int(os.environ.get("ASOF_API_POOL", "4")))
    try:
        yield
    finally:
        await _state.pop("pool").close()


app = FastAPI(title="asof", version="0.1.0", lifespan=lifespan)


async def get_conn():
    async with _state["pool"].acquire() as conn:
        yield conn


def get_llm_dep():
    from core.compiler.llm import get_llm
    return get_llm()


@app.get("/health")
async def health(conn=Depends(get_conn)) -> dict:
    try:
        await conn.fetchval("SELECT 1")
        db = "ok"
    except Exception as e:  # pragma: no cover - reported, not raised
        db = f"error: {type(e).__name__}"
    return {"status": "ok" if db == "ok" else "degraded", "db": db,
            "llm_provider": os.environ.get("ASOF_LLM_PROVIDER", "anthropic")}


@app.post("/compile", response_model=CompileOut)
async def compile_endpoint(body: CompileIn, llm=Depends(get_llm_dep)) -> CompileOut:
    from core.compiler import compile_strategy
    from core.compiler.llm import LLMUsageLimit
    n0 = len(getattr(llm, "calls", []))
    try:
        r = await run_in_threadpool(compile_strategy, body.text, llm=llm,
                                    clarifications=[tuple(x) for x in body.clarifications], verify=body.verify)
    except LLMUsageLimit as e:
        raise HTTPException(429, str(e)) from e
    return CompileOut(status=r.status, spec=r.spec.model_dump(mode="json") if r.spec else None,
                      question=r.question, reason=r.reason, assumptions=r.assumptions,
                      back_translation=r.back_translation, discrepancies=[d.model_dump() for d in r.discrepancies],
                      llm_calls=len(getattr(llm, "calls", [])) - n0)


@app.post("/backtest", response_model=BacktestOut)
async def backtest_endpoint(body: BacktestIn, conn=Depends(get_conn)) -> BacktestOut:
    from core.backtest import run
    from core.backtest.rules import EventsUnavailable, uses_events
    if body.end <= body.start:
        raise HTTPException(422, "end must be after start")
    try:
        spec = Strategy.model_validate(body.spec)
    except ValidationError as e:
        raise HTTPException(422, [{"loc": err["loc"], "msg": err["msg"]} for err in e.errors()]) from e
    events = None
    if uses_events(spec) and body.events is not None:
        from core.classifier.store import StoredLabels
        events = await StoredLabels.load(conn, variant=body.events.variant, provider=body.events.provider,
                                         model=body.events.model)
    try:
        r = await run(conn, spec, body.start, body.end, mode=Mode(body.mode), capital=body.capital, events=events)
    except EventsUnavailable as e:
        raise HTTPException(422, f"{e}; pass `events` naming stored labels") from e
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    rets = r.daily_returns()
    return BacktestOut(
        spec=spec.name, mode=body.mode, summary=stats.summary(rets) if len(rets) > 1 else None,
        trades=len(r.trades), equity=[(d, float(v)) for d, v in r.equity],
        trade_log=[_trade(t) for t in r.trades],
        notes=dict(r.notes))


def _trade(t) -> dict:
    from dataclasses import asdict, is_dataclass
    d = asdict(t) if is_dataclass(t) else dict(t)
    return {k: (v if isinstance(v, (int, float, str, type(None))) else str(v)) for k, v in d.items()}
