#!/usr/bin/env python3
"""compare.py - Week 7 model comparison on the Week 5 Copperline Coffee supplier-response team.

Runs all six cases in week-06/test-cases.csv through the unchanged Week 5 pipeline (with the
Week 6 input guardrail) once per model in week-07/prices.csv, and scores each case with the
unchanged Week 6 checks (evaluate.py SPECS + score_case). Nothing from Week 5 or Week 6 is edited:
the model is switched by setting specialists.MODEL, which every model call reads.

For each completed case one JSON record is APPENDED to week-07/runs/compare.jsonl with the fields
timestamp, model, case_id, input, output, input_tokens, output_tokens, seconds, result.
  - input_tokens / output_tokens: the API's own usage numbers, summed over every model call in the case
  - seconds: total elapsed time of every model call in the case (guardrail-blocked cases: 0 calls,
    0 tokens, 0 seconds)
Prompt caching stays off: the pipeline sends no cache_control, and this script warns if the API
reports any cache tokens.

The log is only ever appended to; earlier runs are never overwritten.

The API key is read from API-Key.txt in the folder ABOVE the repository (evaluate.read_api_key).
It is never printed, logged or written to disk.

Usage (from the repository root, with week-05/requirements.txt installed):

    python week-07/compare.py                          # both models, all six cases
    python week-07/compare.py --model claude-haiku-4-5  # one model only
"""

import argparse
import asyncio
import csv
import json
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

WEEK_DIR = Path(__file__).resolve().parent
REPO_DIR = WEEK_DIR.parent
sys.path.insert(0, str(REPO_DIR / "week-06"))

import evaluate as ev  # noqa: E402  (Week 6, unchanged; also puts week-05 on sys.path)

anthropic, sp = ev.anthropic, ev.sp

PRICES_FILE = WEEK_DIR / "prices.csv"
LOG_FILE = WEEK_DIR / "runs" / "compare.jsonl"
PRICE_COLUMNS = ["model", "input_per_million", "output_per_million"]


def load_prices(path=PRICES_FILE):
    with path.open(encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        if reader.fieldnames != PRICE_COLUMNS:
            raise ev.FatalError(f"{path.name} header must be exactly {','.join(PRICE_COLUMNS)}")
        return {r["model"]: (float(r["input_per_million"]), float(r["output_per_million"])) for r in reader}


def cost(prices, model, input_tokens, output_tokens):
    inp, out = prices[model]
    return input_tokens * inp / 1_000_000 + output_tokens * out / 1_000_000


class TimedClient(ev.CountingClient):
    """Week 6 call counter, plus real token usage and elapsed time of every model call."""

    def __init__(self, client):
        super().__init__(client)
        self.seconds = 0.0
        self.input_tokens = 0
        self.output_tokens = 0
        self.cache_tokens = 0

    async def create(self, *args, **kwargs):
        start = time.perf_counter()
        try:
            response = await super().create(*args, **kwargs)
        finally:
            self.seconds += time.perf_counter() - start
        u = response.usage
        self.input_tokens += u.input_tokens
        self.output_tokens += u.output_tokens
        self.cache_tokens += (getattr(u, "cache_creation_input_tokens", 0) or 0) + \
                             (getattr(u, "cache_read_input_tokens", 0) or 0)
        return response


def run_output(run):
    """The case's output: every final draft, or the guardrail notes if nothing was drafted."""
    if run.drafts:
        return "\n\n".join(f"[{d.audience} - {d.about} - {d.verdict}]\n{d.final}" for d in run.drafts)
    return "\n".join(run.notes) or "(no drafts)"


async def run_case(client, case, data, prompts, tmp):
    """Run one case exactly as evaluate.run_one does, but with the timing/usage wrapper."""
    msg = ev.parse_request(case, tmp)
    timed = TimedClient(client)
    run = await ev.pipeline.run_pipeline(timed, ev.ORG_DIR, prompts, data, msg)
    return run, timed


async def compare_model(client, model, cases, data, prompts, prices, key):
    sp.MODEL = model  # specialists.ask reads this global on every call
    print(f"\n=== {model} ===")
    stats = {"model": model, "runs": 0, "passed": 0, "cost": 0.0, "seconds": 0.0, "errors": 0}
    with tempfile.TemporaryDirectory() as tmp:
        for case in cases:
            spec = ev.SPECS[case["id"]]
            try:
                run, timed = await run_case(client, case, data, prompts, tmp)
            except sp.ModelRefusal as e:
                stats["errors"] += 1
                print(f"{case['id']} ERROR - run stopped: {e} (not logged)")
                continue
            except BaseException as e:  # noqa: BLE001 - MCP wraps errors in exception groups
                err = ev._leaf(e)
                if isinstance(err, ev.FATAL_API):
                    raise ev.FatalError(f"{type(err).__name__} from the Anthropic API for {model}") from None
                if isinstance(err, (KeyboardInterrupt, SystemExit)):
                    raise err
                stats["errors"] += 1
                print(f"{case['id']} ERROR - run did not complete: {type(err).__name__}: "
                      f"{ev.scrub(str(err), key)} (not logged)")
                continue

            checks = ev.score_case(spec, run, timed.calls, data)
            failed = [desc for ok, desc in checks if not ok]
            result = "FAIL" if failed or not checks else "PASS"
            record = {
                "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "model": model,
                "case_id": case["id"],
                "input": case["request"],
                "output": run_output(run),
                "input_tokens": timed.input_tokens,
                "output_tokens": timed.output_tokens,
                "seconds": round(timed.seconds, 3),
                "result": result,
            }
            with LOG_FILE.open("a", encoding="utf-8") as fh:  # append only, never overwrite
                fh.write(ev.scrub(json.dumps(record, ensure_ascii=False), key) + "\n")

            c = cost(prices, model, timed.input_tokens, timed.output_tokens)
            stats["runs"] += 1
            stats["passed"] += result == "PASS"
            stats["cost"] += c
            stats["seconds"] += timed.seconds
            served = ", ".join(sorted(run.usage.served_models)) or "none (no model call)"
            line = (f"{case['id']} {result} | calls {timed.calls} | tokens {timed.input_tokens}/"
                    f"{timed.output_tokens} | ${c:.4f} | {timed.seconds:.1f}s | served: {served}")
            if failed:
                line += " - " + "; ".join(failed)
            if timed.cache_tokens:
                line += f" | WARNING: {timed.cache_tokens} cache tokens reported (caching should be off)"
            print(ev.scrub(line, key), flush=True)
    return stats


def summary(all_stats, total_cases):
    out = ["\nSUMMARY (averages are per completed case run)"]
    for s in all_stats:
        n = s["runs"]
        avg_cost = s["cost"] / n if n else 0.0
        avg_sec = s["seconds"] / n if n else 0.0
        line = (f"{s['model']}: passed {s['passed']} of {total_cases} | "
                f"average cost per run ${avg_cost:.4f} | average seconds per run {avg_sec:.1f}")
        if s["errors"]:
            line += f" | {s['errors']} run(s) did not complete"
        out.append(line)
    return "\n".join(out)


def main():
    parser = argparse.ArgumentParser(description="Week 7 model comparison on the Copperline pipeline.")
    parser.add_argument("--model", action="append", help="run only this model from prices.csv (repeatable)")
    args = parser.parse_args()

    key = None
    try:
        prices = load_prices()
        models = args.model or list(prices)
        unknown = [m for m in models if m not in prices]
        if unknown:
            raise ev.FatalError(f"no price in {PRICES_FILE.name} for {unknown}")
        cases = ev.load_cases()
        data = ev.supply.SupplyData(ev.ORG_DIR)
        prompts = sp.load_prompts(ev.ORG_DIR)
        problems = ev.check_ground_truth(data)
        if problems:
            raise ev.FatalError("expected coverage numbers do not match the data: " + "; ".join(problems))
        key = ev.read_api_key()
        client = anthropic.AsyncAnthropic(api_key=key, max_retries=5)

        async def go():
            for m in models:  # confirm each model id exists for this key before spending tokens
                try:
                    info = await client.models.retrieve(m)
                except ev.FATAL_API as e:
                    raise ev.FatalError(f"model '{m}' is not available to this API key ({type(e).__name__})") from None
                print(f"Model verified: {m} ({info.display_name})")
            LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
            return [await compare_model(client, m, cases, data, prompts, prices, key) for m in models]

        all_stats = asyncio.run(go())
    except ev.FatalError as e:
        sys.exit(ev.scrub(f"Error: {e}.", key))

    print(summary(all_stats, len(cases)))
    print(f"(Appended completed runs to {LOG_FILE.relative_to(REPO_DIR)})")


if __name__ == "__main__":
    main()
