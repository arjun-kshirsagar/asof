"""python -m core.compiler "Own S&P 500 names with FCF yield above 6%..." [--answer "Q" "A"]... [--no-verify] [--provider anthropic|openai|codex]

Makes real LLM calls (3-6 per strategy). Prints the question, or the spec as YAML plus
the verifier's back-translation and the assumptions for you to confirm.
"""
import argparse
import logging

from core.compiler import compile_strategy
from core.compiler.llm import get_llm
from core.spec import dump_spec


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("text")
    p.add_argument("--answer", nargs=2, action="append", metavar=("QUESTION", "ANSWER"), default=[])
    p.add_argument("--no-verify", action="store_true")
    p.add_argument("--provider", choices=["anthropic", "openai", "codex", "claude-cli"], help="default: ASOF_LLM_PROVIDER or anthropic")
    args = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    llm = get_llm(args.provider)
    r = compile_strategy(args.text, llm=llm, clarifications=[tuple(a) for a in args.answer],
                         verify=not args.no_verify)
    print(f"\nstatus: {r.status}")
    if r.question:
        print(f"question: {r.question}")
    if r.reason:
        print(f"reason: {r.reason}")
    if r.spec:
        print("\n# spec (confirm before use)\n" + dump_spec(r.spec))
    if r.assumptions:
        print("assumptions:\n" + "\n".join(f"  - {a}" for a in r.assumptions))
    if r.back_translation:
        print(f"\nverifier back-translation:\n{r.back_translation}")
    for d in r.discrepancies:
        print(f"  {d.kind}: {d.field}: {d.detail}")
    tokens = sum(c.input_tokens + c.output_tokens for c in llm.calls)
    print(f"\n{len(llm.calls)} LLM calls, {tokens:,} tokens, "
          f"{sum(c.cache_read_tokens for c in llm.calls):,} read from cache")


if __name__ == "__main__":
    main()
