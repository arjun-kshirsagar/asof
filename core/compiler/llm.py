"""The one place that talks to Claude. Agents ask for a validated Pydantic object.

Configuration comes from the environment (never hardcoded at call sites):
  ASOF_LLM_MODEL   default claude-opus-5-5
  ASOF_LLM_EFFORT  default high (accuracy-sensitive translation)
Credentials: `ant auth login`, or ANTHROPIC_API_KEY.

Every call is logged to logs/llm_calls.jsonl: agent, model, prompt hash, latency,
token usage including cache reads, stop reason. Refused requests fall back server-side
(`fallbacks: "default"`); a refusal that survives the fallback raises LLMRefused.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Protocol, TypeVar

from pydantic import BaseModel, ValidationError

from core.compiler.wire import strict_schema
from core.config import load_env

log = logging.getLogger("asof.llm")
T = TypeVar("T", bound=BaseModel)
LOG_PATH = Path(__file__).resolve().parents[2] / "logs/llm_calls.jsonl"
FALLBACK_BETA = "server-side-fallback-2026-07-01"


class LLMError(RuntimeError):
    pass


class LLMRefused(LLMError):
    pass


@dataclass(frozen=True, slots=True)
class CallRecord:
    agent: str
    model: str
    prompt_hash: str
    latency_ms: int
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    stop_reason: str


class LLM(Protocol):
    """ask() returns an instance of `schema` or raises LLMError."""

    def ask(self, *, agent: str, system: list[str], user: str, schema: type[T]) -> T: ...


def prompt_hash(system: list[str], user: str, schema: type[BaseModel]) -> str:
    h = hashlib.sha256()
    for part in (*system, user, json.dumps(strict_schema(schema), sort_keys=True)):
        h.update(part.encode())
        h.update(b"\0")
    return h.hexdigest()[:16]


def write_log(rec: CallRecord, path: Path | None = None) -> None:
    path = path or LOG_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps({"ts": time.time(), **asdict(rec)}) + "\n")


class AnthropicLLM:
    def __init__(self, model: str | None = None, effort: str | None = None, max_tokens: int = 16000):
        import anthropic

        load_env()
        self.model = model or os.environ.get("ASOF_LLM_MODEL", "claude-opus-5-5")
        self.effort = effort or os.environ.get("ASOF_LLM_EFFORT", "high")
        self.max_tokens = max_tokens
        self.client = anthropic.Anthropic()
        self.calls: list[CallRecord] = []

    def ask(self, *, agent: str, system: list[str], user: str, schema: type[T]) -> T:
        # The shared reference (system[0]) is identical for every agent and cached; the
        # agent's role prompt follows it.
        blocks = [{"type": "text", "text": s} for s in system]
        blocks[0]["cache_control"] = {"type": "ephemeral"}
        import anthropic

        t0 = time.monotonic()
        try:
            response = self.client.beta.messages.create(
                model=self.model,
                max_tokens=self.max_tokens,
                system=blocks,
                messages=[{"role": "user", "content": user}],
                output_config={"effort": self.effort,
                               "format": {"type": "json_schema", "schema": strict_schema(schema)}},
                betas=[FALLBACK_BETA],
                fallbacks="default",
            )
        except anthropic.APIStatusError as e:
            raise LLMError(f"{agent}: API error {e.status_code}: {e.message}") from e
        except anthropic.APIConnectionError as e:
            raise LLMError(f"{agent}: connection error: {e}") from e
        u = response.usage
        rec = CallRecord(
            agent=agent, model=response.model, prompt_hash=prompt_hash(system, user, schema),
            latency_ms=round((time.monotonic() - t0) * 1000),
            input_tokens=u.input_tokens, output_tokens=u.output_tokens,
            cache_read_tokens=u.cache_read_input_tokens or 0,
            cache_write_tokens=u.cache_creation_input_tokens or 0,
            stop_reason=response.stop_reason or "",
        )
        self.calls.append(rec)
        write_log(rec)
        log.info("%s %s %dms in=%d out=%d cache_read=%d", agent, rec.model, rec.latency_ms,
                 rec.input_tokens, rec.output_tokens, rec.cache_read_tokens)
        if response.stop_reason == "refusal":
            raise LLMRefused(f"{agent}: refused ({getattr(response.stop_details, 'category', None)})")
        if response.stop_reason == "max_tokens":
            raise LLMError(f"{agent}: output truncated at max_tokens")
        text = next((b.text for b in response.content if b.type == "text"), None)
        if text is None:
            raise LLMError(f"{agent}: no text block in response")
        try:
            return schema.model_validate_json(text)
        except ValidationError as e:
            raise LLMError(f"{agent}: output did not match schema: {e}") from e
