"""The one place that talks to an LLM provider. Agents ask for a validated Pydantic object.

The provider is chosen by config: get_llm() reads ASOF_LLM_PROVIDER (default
"anthropic"). Everything else in the compiler only sees the LLM protocol.

  anthropic  ASOF_LLM_MODEL (default claude-opus-5-5), ASOF_LLM_EFFORT (default high).
             Credentials: `ant auth login`, or ANTHROPIC_API_KEY. Refused requests fall
             back server-side (`fallbacks: "default"`).
  openai     ASOF_OPENAI_MODEL (required, no default), ASOF_OPENAI_EFFORT (default
             high). Credentials: OPENAI_API_KEY. Responses API with strict JSON-schema
             output and store=False.
  claude-cli Claude Code in print mode (`claude -p`) on a Claude subscription: no API
             billing. ASOF_CLAUDE_CLI_CONFIG_DIR (the account's config dir, e.g. the
             one behind a `claude_<name>` alias), ASOF_CLAUDE_CLI_MODEL (default
             sonnet), ASOF_CLAUDE_CLI_EFFORT (default high). Our system prompt
             replaces Claude Code's, tools and MCP servers are off, and each call runs
             in an empty temp dir, so it is close to a bare model call.
  codex      The Codex CLI (`codex exec`) on a ChatGPT plan: no API key, uses the plan's
             allowance. ASOF_CODEX_MODEL (default: the plan's Codex default),
             ASOF_CODEX_EFFORT (default high), ASOF_CODEX_TIMEOUT seconds (default 600).
             Credentials: `codex login`. Codex is an agent with its own system prompt
             in front of ours, so results are "our prompts inside Codex", not a bare
             model call; label them that way.

Every call is logged to logs/llm_calls.jsonl: agent, provider, model, prompt hash,
latency, token usage including cache reads, stop reason. A refusal raises LLMRefused.
Keep one provider and model per experiment run; the log says which was used.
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


class LLMUsageLimit(LLMError):
    """The plan's or account's quota is used up. Not a compile failure: stop and retry later."""


@dataclass(frozen=True, slots=True)
class CallRecord:
    agent: str
    provider: str
    model: str
    prompt_hash: str
    latency_ms: int
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    stop_reason: str
    cost_usd: float | None = None  # list-price figure some providers report; notional on subscriptions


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


def _parse(agent: str, text: str | None, schema: type[T]) -> T:
    if not text:
        raise LLMError(f"{agent}: no text in response")
    try:
        return schema.model_validate_json(text)
    except ValidationError as e:
        raise LLMError(f"{agent}: output did not match schema: {e}") from e


def _record(calls: list[CallRecord], rec: CallRecord) -> None:
    calls.append(rec)
    write_log(rec)
    log.info("%s %s %s %dms in=%d out=%d cache_read=%d", rec.agent, rec.provider, rec.model,
             rec.latency_ms, rec.input_tokens, rec.output_tokens, rec.cache_read_tokens)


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
        blocks = [{"type": "text", "text": s} for s in system if s]
        if blocks:
            blocks[0]["cache_control"] = {"type": "ephemeral"}
        import anthropic

        t0 = time.monotonic()
        try:
            response = self.client.beta.messages.create(
                model=self.model,
                max_tokens=self.max_tokens,
                **({"system": blocks} if blocks else {}),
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
            agent=agent, provider="anthropic", model=response.model, prompt_hash=prompt_hash(system, user, schema),
            latency_ms=round((time.monotonic() - t0) * 1000),
            input_tokens=u.input_tokens, output_tokens=u.output_tokens,
            cache_read_tokens=u.cache_read_input_tokens or 0,
            cache_write_tokens=u.cache_creation_input_tokens or 0,
            stop_reason=response.stop_reason or "",
        )
        _record(self.calls, rec)
        if response.stop_reason == "refusal":
            raise LLMRefused(f"{agent}: refused ({getattr(response.stop_details, 'category', None)})")
        if response.stop_reason == "max_tokens":
            raise LLMError(f"{agent}: output truncated at max_tokens")
        return _parse(agent, next((b.text for b in response.content if b.type == "text"), None), schema)


class OpenAILLM:
    """Same contract as AnthropicLLM, through OpenAI's Responses API.

    The system parts are joined into `instructions`; system[0] (the shared reference)
    comes first, so OpenAI's automatic prefix caching reuses it across agents.
    """

    def __init__(self, model: str | None = None, effort: str | None = None, max_tokens: int = 16000):
        import openai

        load_env()
        self.model = model or os.environ.get("ASOF_OPENAI_MODEL")
        if not self.model:
            raise LLMError("set ASOF_OPENAI_MODEL to use the openai provider")
        self.effort = effort or os.environ.get("ASOF_OPENAI_EFFORT", "high")
        self.max_tokens = max_tokens
        self.client = openai.OpenAI()
        self.calls: list[CallRecord] = []

    def ask(self, *, agent: str, system: list[str], user: str, schema: type[T]) -> T:
        import openai

        t0 = time.monotonic()
        try:
            response = self.client.responses.create(
                model=self.model,
                **({"instructions": "\n\n".join(x for x in system if x)} if any(system) else {}),
                input=user,
                max_output_tokens=self.max_tokens,
                reasoning={"effort": self.effort},
                text={"format": {"type": "json_schema", "name": schema.__name__,
                                 "schema": strict_schema(schema), "strict": True}},
                prompt_cache_key=f"asof-{agent}",
                store=False,
            )
        except openai.APIStatusError as e:
            raise LLMError(f"{agent}: API error {e.status_code}: {e.message}") from e
        except openai.APIConnectionError as e:
            raise LLMError(f"{agent}: connection error: {e}") from e
        u = response.usage
        details = getattr(u, "input_tokens_details", None)
        incomplete = getattr(response.incomplete_details, "reason", None) if response.incomplete_details else None
        refusal = next((c.refusal for o in response.output if o.type == "message"
                        for c in o.content if c.type == "refusal"), None)
        stop = "refusal" if refusal is not None else (incomplete or response.status or "")
        rec = CallRecord(
            agent=agent, provider="openai", model=response.model, prompt_hash=prompt_hash(system, user, schema),
            latency_ms=round((time.monotonic() - t0) * 1000),
            input_tokens=u.input_tokens if u else 0, output_tokens=u.output_tokens if u else 0,
            cache_read_tokens=(getattr(details, "cached_tokens", 0) or 0) if details else 0,
            cache_write_tokens=(getattr(details, "cache_write_tokens", 0) or 0) if details else 0,
            stop_reason=stop,
        )
        _record(self.calls, rec)
        if refusal is not None or incomplete == "content_filter":
            raise LLMRefused(f"{agent}: refused ({refusal or incomplete})")
        if incomplete == "max_output_tokens":
            raise LLMError(f"{agent}: output truncated at max_output_tokens")
        if response.status != "completed":
            raise LLMError(f"{agent}: response {response.status} ({incomplete})")
        return _parse(agent, response.output_text, schema)


class CodexCLILLM:
    """Same contract, through `codex exec` with --output-schema.

    Each call runs in a fresh empty temp directory with a read-only sandbox, no
    persisted session, and the user's Codex config and rules ignored (so no MCP servers,
    no project AGENTS.md, no model override from config.toml). The prompt goes in on
    stdin; the final message is read from -o and validated like the other providers.
    """

    PREAMBLE = ("Answer from this prompt alone. Do not run commands or read files. Your final "
                "message must be only the JSON object the output schema describes.")

    def __init__(self, model: str | None = None, effort: str | None = None, timeout: int | None = None,
                 binary: str | None = None):
        import shutil

        load_env()
        self.binary = binary or shutil.which("codex")
        if not self.binary:
            raise LLMError("codex CLI not found on PATH; install it and run `codex login`")
        self.model = model or os.environ.get("ASOF_CODEX_MODEL") or None
        self.effort = effort or os.environ.get("ASOF_CODEX_EFFORT", "high")
        self.timeout = timeout or int(os.environ.get("ASOF_CODEX_TIMEOUT", "600"))
        self.calls: list[CallRecord] = []

    def command(self, workdir: str) -> list[str]:
        cmd = [self.binary, "exec", "--ephemeral", "--skip-git-repo-check", "--sandbox", "read-only",
               "--ignore-rules", "--ignore-user-config", "--color", "never", "--json",
               "-C", workdir, "--output-schema", "schema.json", "-o", "out.txt",
               "-c", f'model_reasoning_effort="{self.effort}"']
        if self.model:
            cmd += ["-m", self.model]
        return cmd + ["-"]

    def ask(self, *, agent: str, system: list[str], user: str, schema: type[T]) -> T:
        import subprocess
        import tempfile

        prompt = (f"<instructions>\n{self.PREAMBLE}\n\n" + "\n\n".join(x for x in system if x)
                  + f"\n</instructions>\n\n{user}")
        t0 = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="asof-codex-") as d:
            Path(d, "schema.json").write_text(json.dumps(strict_schema(schema)))
            try:
                proc = subprocess.run(self.command(d), input=prompt, cwd=d, capture_output=True,
                                      text=True, timeout=self.timeout)
            except subprocess.TimeoutExpired as e:
                raise LLMError(f"{agent}: codex timed out after {self.timeout}s") from e
            out = Path(d, "out.txt")
            text = out.read_text() if out.exists() else None
        usage, errors, tool_items = {}, [], 0
        for line in proc.stdout.splitlines():
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            if ev.get("type") == "turn.completed":
                usage = ev.get("usage") or {}
            elif ev.get("type") in ("error", "turn.failed"):
                errors.append(str(ev.get("message") or (ev.get("error") or {}).get("message")))
            elif ev.get("type") == "item.completed" and (ev.get("item") or {}).get("type") not in (
                    "agent_message", "reasoning", "error"):
                tool_items += 1
        failed = proc.returncode != 0 or (errors and not usage)
        rec = CallRecord(
            agent=agent, provider="codex", model=self.model or "codex-default",
            prompt_hash=prompt_hash(system, user, schema), latency_ms=round((time.monotonic() - t0) * 1000),
            input_tokens=usage.get("input_tokens", 0),
            output_tokens=usage.get("output_tokens", 0) + usage.get("reasoning_output_tokens", 0),
            cache_read_tokens=usage.get("cached_input_tokens", 0) or 0,
            cache_write_tokens=usage.get("cache_write_input_tokens", 0) or 0,
            stop_reason="failed" if failed else ("completed" if not tool_items else f"completed_after_{tool_items}_tool_items"),
        )
        _record(self.calls, rec)
        if failed:
            detail = "; ".join(errors) or proc.stderr.strip()[-500:] or f"exit {proc.returncode}"
            low = detail.lower()
            if "usage limit" in low or "rate limit" in low or "429" in low:
                raise LLMUsageLimit(f"{agent}: codex usage limit: {detail[:300]}")
            raise LLMError(f"{agent}: codex failed: {detail[:500]}")
        return _parse(agent, text, schema)


class ClaudeCLILLM:
    """Same contract, through Claude Code print mode with --json-schema."""

    def __init__(self, model: str | None = None, effort: str | None = None, config_dir: str | None = None,
                 timeout: int | None = None, binary: str | None = None):
        import shutil

        load_env()
        self.binary = binary or shutil.which("claude")
        if not self.binary:
            raise LLMError("claude CLI not found on PATH")
        self.model = model or os.environ.get("ASOF_CLAUDE_CLI_MODEL", "sonnet")
        self.effort = effort or os.environ.get("ASOF_CLAUDE_CLI_EFFORT", "high")
        self.config_dir = config_dir or os.environ.get("ASOF_CLAUDE_CLI_CONFIG_DIR") or None
        self.timeout = timeout or int(os.environ.get("ASOF_CLAUDE_CLI_TIMEOUT", "600"))
        self.calls: list[CallRecord] = []

    def command(self, system_file: str, schema: dict) -> list[str]:
        return [self.binary, "-p", "--model", self.model, "--effort", self.effort, "--output-format", "json",
                "--json-schema", json.dumps(schema), "--system-prompt-file", system_file,
                "--tools", "", "--strict-mcp-config", "--no-session-persistence"]

    def ask(self, *, agent: str, system: list[str], user: str, schema: type[T]) -> T:
        import subprocess
        import tempfile

        # An empty system prompt would fall back to Claude Code's own; use a neutral one.
        sys_text = "\n\n".join(x for x in system if x) or "Follow the instructions in the user's message."
        env = {**os.environ, **({"CLAUDE_CONFIG_DIR": self.config_dir} if self.config_dir else {})}
        t0 = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="asof-claude-") as d:
            sp = Path(d, "system.txt")
            sp.write_text(sys_text)
            try:
                proc = subprocess.run(self.command(str(sp), strict_schema(schema)), input=user, cwd=d, env=env,
                                      capture_output=True, text=True, timeout=self.timeout)
            except subprocess.TimeoutExpired as e:
                raise LLMError(f"{agent}: claude timed out after {self.timeout}s") from e
        try:
            out = json.loads(proc.stdout)
        except json.JSONDecodeError:
            out = {}
        u = out.get("usage") or {}
        models = list((out.get("modelUsage") or {}).keys())
        failed = proc.returncode != 0 or out.get("is_error") or not out
        rec = CallRecord(
            agent=agent, provider="claude-cli", model=models[0] if models else self.model,
            prompt_hash=prompt_hash(system, user, schema), latency_ms=round((time.monotonic() - t0) * 1000),
            input_tokens=(u.get("input_tokens") or 0) + (u.get("cache_creation_input_tokens") or 0),
            output_tokens=u.get("output_tokens") or 0,
            cache_read_tokens=u.get("cache_read_input_tokens") or 0,
            cache_write_tokens=u.get("cache_creation_input_tokens") or 0,
            stop_reason="failed" if failed else str(out.get("stop_reason") or out.get("subtype") or ""),
            cost_usd=out.get("total_cost_usd"),
        )
        _record(self.calls, rec)
        if failed:
            detail = str(out.get("result") or out.get("api_error_status") or proc.stderr.strip()[-500:]
                         or f"exit {proc.returncode}")
            low = detail.lower()
            if "usage limit" in low or "rate limit" in low or "429" in low or "limit reached" in low:
                raise LLMUsageLimit(f"{agent}: claude usage limit: {detail[:300]}")
            raise LLMError(f"{agent}: claude failed: {detail[:500]}")
        if out.get("stop_reason") == "refusal":
            raise LLMRefused(f"{agent}: refused")
        structured = out.get("structured_output")
        if structured is not None:
            try:
                return schema.model_validate(structured)
            except ValidationError as e:
                raise LLMError(f"{agent}: output did not match schema: {e}") from e
        return _parse(agent, out.get("result"), schema)


PROVIDERS = {"anthropic": AnthropicLLM, "openai": OpenAILLM, "codex": CodexCLILLM, "claude-cli": ClaudeCLILLM}


def get_llm(provider: str | None = None) -> LLM:
    """The configured provider: argument, else ASOF_LLM_PROVIDER, else anthropic."""
    load_env()
    name = (provider or os.environ.get("ASOF_LLM_PROVIDER") or "anthropic").lower()
    if name not in PROVIDERS:
        raise LLMError(f"unknown LLM provider {name!r}; choose one of {sorted(PROVIDERS)}")
    return PROVIDERS[name]()


def describe(llm) -> tuple[str, str]:
    """(provider, model) for records and reports."""
    names = {AnthropicLLM: "anthropic", OpenAILLM: "openai", CodexCLILLM: "codex", ClaudeCLILLM: "claude-cli"}
    provider = names.get(type(llm), type(llm).__name__)
    return provider, getattr(llm, "model", None) or f"{provider}-default"
