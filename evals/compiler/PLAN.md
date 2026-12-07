# Compiler eval: analysis plan

Written before any live run (AGENTS.md: plan first, no changes after seeing results).

## Question

How accurately does the three-agent compiler turn plain-English strategies into specs,
and does the verifier agent help?

## Set-up

- **Cases:** `cases.yaml`, 40 cases: 27 precise, 8 ambiguous (each has a scripted
  answer and a gold spec for after the answer), 5 inexpressible. Each run records the
  file's hash. The file is frozen once the first full run starts. Fixing a wrong gold
  later is allowed only as a new version of the file, with the old run re-scored and
  both versions reported.
- **Provider and model:** one per run, recorded in the report. The provider is the
  human's choice at run time.
- **Compiler version:** the T14 compiler plus one change made before any eval run
  (2026-12-07). Verifier findings carry `about` (`spec_adds` / `spec_differs`), and
  `spec_adds` findings on fields still at their default are dropped by code. This was
  found in a single live smoke test on a p01-like text, not by running the eval set.
- **Conditions:** every case is compiled with the verifier on and with it off
  (`verify=False`). Everything else is the same (`max_drafts=3`, clarifier on).
- **Ambiguous cases:** compiled once with no clarifications (scored for
  clarification), then again with `(the model's question, the scripted answer)`.
  If the model asked nothing, the answer is still supplied.

## Metrics (implemented in `core/compiler/evaluate.py`)

1. **Field accuracy.** A spec is flattened into 23 fields (`canonicalize`). Kill
   criterion ids and descriptions, cluster names and event topics are not scored.
   Lists are compared as unordered sets. Graded specs are the precise cases' first
   compile and the ambiguous cases' answered compile. A spec that didn't compile
   scores 0 on every field. Reported three ways:
   - over all fields
   - **over fields the text sets (primary)**, i.e. where the gold differs from an
     empty spec's defaults. "All fields" is inflated by defaults the model can't get
     wrong.
   - exact-spec rate
2. **Backtest equivalence.** PIT backtest over 2019-01-01 to 2024-12-31. The equity
   curves must match to a relative 1e-9. Identical canonical specs count as
   equivalent without a run. Specs with event conditions are "untested" until T16
   provides labels. Reported as equivalent / tested.
3. **Clarification precision and recall.** Positives are the 8 ambiguous cases;
   negatives are the 27 precise ones. "Asked" means the first compile returned
   `needs_clarification`, whether the clarifier asked first or the verifier found an
   ambiguity.
4. **Inexpressible detection.** Out of 5.

## Comparisons and how they're read

- **Primary:** verifier on vs off, on non-default field accuracy and on exact-spec
  rate. With 35 graded specs, no significance test is claimed. The report gives the
  per-case discordant counts (on-right/off-wrong vs on-wrong/off-right) so the reader
  can see how much of the difference comes from a few cases.
- **Secondary:** clarification precision and recall on vs off. The verifier can raise
  recall (ambiguities found after drafting) at a cost in precision.
- A result where the verifier doesn't help, or hurts, is reported as it is.

## Known limits, stated up front

- The gold specs were written by the coding agent (Claude) that built the compiler,
  and follow the wording conventions at the top of `cases.yaml`. A human should read
  the golds before the results are cited. Disagreements on ops (`>` vs `>=`) are the
  likeliest; backtest equivalence shows whether they matter.
- One sample per case and setting. LLM outputs vary between runs, so a difference of
  one or two cases is noise.
- The eval set was written alongside the reference prompt, so it measures in-domain
  accuracy. Strategies written by other people would likely score lower.

## Procedure and cost gate

1. Pilot: 3 cases (`p01_fcf_yield,p03_googl_meta_thesis,a01_cheap_growth`), both
   settings, to measure the cost per case. The pilot isn't used to change prompts or
   cases.
2. The human approves the full run's estimated cost.
3. Full run of all 40 cases in both settings. `report.md` and `attempts.jsonl` are
   committed under `research/results/compiler_eval/<run>/`.
