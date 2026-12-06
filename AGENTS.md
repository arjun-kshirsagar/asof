# AGENTS.md

Instructions for coding agents working on `asof`. The README describes what the
project is and holds the task list. This file says how to work on it.

## Picking work

1. Read `README.md`, especially **Design rules** and **Tasks**.
2. Take the **first unchecked task whose `deps` are all checked**. Do one task at a time.
3. If the task is tagged `[decision]`, ask the human the question it names
   before writing any code. If it's tagged `[human]`, skip it.
4. If a task turns out to be too big, split it into sub-tasks in the README
   (`T12a`, `T12b`, …) and do the first one.
5. Don't start backlog items unless the human asks for them.

## Definition of done

A task is done only when all of these hold:

- [ ] The acceptance criteria in the README task are met.
- [ ] `uv run pytest` passes, with Postgres running (`docker compose up -d`).
      DB tests skip without Postgres, and a skipped run doesn't count.
- [ ] New behaviour has tests. Anything that touches time has a test proving
      it can't see the future.
- [ ] The README task is ticked with the commit hash, and any deviation from
      the task text is noted under the task in one line.
- [ ] If you made a design choice the README doesn't cover, add it to the
      relevant README section.

## Invariants (never break these)

- **Fundamentals:** all reads go through `core.pit`. Never query `facts` directly
  for a backtest or daily evaluation. `NAIVE` mode exists only for the experiments.
- **Visibility:** a filing is visible from the day after its `filed` date. For
  8-Ks, it is visible from `acceptanceDateTime`.
- **LLM output:** it is only ever a spec (which the human confirms) or a label
  with a verbatim quote. It never triggers an order, a position change or a
  sizing change. No code path may place an order.
- **Kill criteria:** never price-based. The schema enforces this, so don't
  weaken the validator.
- **Valuation:** deterministic code only.
- **Experiments:** write the analysis plan before running anything. Never change
  an experiment after seeing results just to make the effect appear. Report null
  results.
- **Secrets and personal data:** API keys, the SEC User-Agent and Telegram tokens
  come from environment variables only. Never commit `.env`, filing text or raw
  data dumps. Never hardcode anyone's email.
- **SEC fair access:** stay at or under 8 req/s and always send `SEC_USER_AGENT`.

## Code conventions

- Python 3.12 managed with `uv`. Add dependencies with `uv add` (or `uv add --dev`).
- Postgres access goes through `asyncpg`. Schema changes go in `core/db/schema.sql`
  and must be idempotent (`IF NOT EXISTS`). Add a migration file only if a change
  can't be made idempotent.
- Pydantic models use `extra="forbid"`. Prefer `Literal` to free strings.
- Unit tests never touch the network. Use JSON fixtures in `tests/fixtures/`.
  LLM calls are mocked in unit tests. Eval runs make real calls and save their
  outputs under `research/results/` or `evals/`.
- The LLM provider is set by config (`ASOF_LLM_PROVIDER`: `anthropic`, the default,
  `openai`, `codex` for the Codex CLI on a ChatGPT plan, or `claude-cli` for
  Claude Code print mode on a Claude subscription), and all calls go through `core.compiler.llm` (`get_llm()`), each
  through its official SDK. Model IDs come from config or env, never hardcoded inline.
  Keep one provider and model per experiment run. Log every LLM call (prompt hash, model, latency, tokens).
- Keep modules small and the spec small. If a strategy can't be expressed, it
  should fail to compile. Don't grow the schema to fit one example.

## Commands

```bash
docker compose up -d                         # Postgres on :5433
uv sync
uv run pytest -q
uv run python -m core.db init
uv run python -m core.ingest.edgar --file data/seed_tickers.txt   # needs SEC_USER_AGENT
```

## Git

- One task per branch: `task/T05-prices`.
- Commit message: `T05: daily price ingester`, with a short body if needed.
- Agents may merge a task branch into `main` once the task meets the definition
  of done. Use a merge commit: `Merge T05: daily prices`.
- Don't push to `main`. The human pushes.
- Never commit `.env`, `data/raw/`, filing text or large result dumps
  (summaries and charts are fine).

## When to stop and ask

- A `[decision]` task.
- Anything that costs money: a paid data plan, creating AWS resources, or large LLM eval runs.
- A change to a design rule or invariant.
- A data-coverage gap big enough to affect an experiment's conclusion.
