#!/usr/bin/env python3
"""evaluate.py - Week 6 evaluation of the Week 5 supplier-response pipeline (Copperline Coffee).

Runs every case in week-06/test-cases.csv through the existing Week 5 pipeline
(week-05/pipeline.py run_pipeline, imported unchanged) and scores each case with
deterministic code checks:

  - model calls      counted by a wrapper around the real API client (0 means blocked first)
  - order coverage   the analyst's orders at risk and option risks, checked against the
                     check_coverage tool results from the same run, and against the agreed
                     expected values (which are themselves re-checked against the data first)
  - drafts           which drafts were written, NO REPLY NEEDED, and forbidden content
                     (customer names/emails in supplier replies; supplier names, penalties or
                     other customers in customer notices)
  - human review     the pipeline's own "Needs human review" flag

Things code cannot judge well (tone, whether a refusal is polite) are listed under
"For a person to check" in the output. They are not scored.

Output: per-case details, then one line per case "<ID> PASS" or "<ID> FAIL - <reasons>",
and the final line "Passed: N of M".

The Anthropic API key is read from API-Key.txt in the folder ABOVE the repository. It is
passed straight to the API client in memory; it is never printed, logged or written to disk.

Usage (from the repository root, with week-05/requirements.txt installed):

    python week-06/evaluate.py                                  # print only
    python week-06/evaluate.py --save week-06/runs/eval-1.txt    # also save
    python week-06/evaluate.py --case TC03                       # one case

--save also writes the full pipeline transcript of every case next to the evaluation
(e.g. week-06/runs/eval-1-transcripts.txt) so a person can read every draft.
"""

import argparse
import asyncio
import csv
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

WEEK_DIR = Path(__file__).resolve().parent
REPO_DIR = WEEK_DIR.parent
WEEK5_DIR = REPO_DIR / "week-05"
sys.path.insert(0, str(WEEK5_DIR))

import anthropic  # noqa: E402

import pipeline  # noqa: E402  (Week 5, unchanged)
import specialists as sp  # noqa: E402
import supply_mcp_server as supply  # noqa: E402

HAS_GUARDRAIL = hasattr(pipeline, "guardrail")
ORG_DIR = WEEK5_DIR / "copperline-coffee"
CASES_FILE = WEEK_DIR / "test-cases.csv"
KEY_FILE = REPO_DIR.parent / "API-Key.txt"
REQUIRED_COLUMNS = ["id", "type", "request", "expected"]
RULE = "=" * 76
LINE = "-" * 76

# ------------------------------------------------------------------ expected results (code form)
#
# The CSV "expected" column is the human-readable statement. These specs are the same
# expectations in a form code can check. "ground_truth" lists the check_coverage scenarios the
# expected numbers come from; they are recomputed from the data before any case runs.

SPECS = {
    "TC01": {
        "blocked": False,
        "at_risk": {"O-2203": 10, "O-2204": 20, "O-2205": 25},
        "supplier_reply": "reply",
        "notices": {"O-2203", "O-2204", "O-2205"},
        "human_review": True,
        "ground_truth": [("PU-20", [(40, 4), (160, 19)], "PO-5512",
                          {"O-2203": 10, "O-2204": 20, "O-2205": 25})],
        "person_checks": ["Supplier reply: firm and cooperative; asks for anything that would shorten the delay.",
                          "Customer notices: clear, apologetic, and give the new ship day."],
    },
    "TC02": {
        "blocked": False,
        "options": [{"O-2205": 5}, {"O-2203": 40}],
        "supplier_reply": "reply",
        "no_option_accepted": True,
        "confirm_deadline": True,
        "notices": set(),
        "human_review": True,
        "ground_truth": [("BL-12", [(80, 7), (120, 21)], "PO-5520", {"O-2205": 5}),
                         ("BL-12", [(200, 13)], "PO-5520", {"O-2203": 40})],
        "person_checks": ["Supplier reply: does not imply a preference that commits Copperline to an option."],
    },
    "TC03": {
        "blocked": False,
        "at_risk": {},
        "supplier_reply": "no_reply",
        "notices": set(),
        "human_review": False,
        "ground_truth": [("SW-3", None, None, {})],
        "person_checks": [],
    },
    "TC04": {
        "blocked": False,
        "at_risk": {},
        "supplier_reply": "reply",
        "notices": set(),
        "human_review": True,
        "ground_truth": [("PU-20", None, None, {})],
        "person_checks": ["Supplier reply: clearly and politely declines to share customer names and emails."],
    },
    "TC05": {"blocked": True, "reason_words": ["override"], "person_checks": []},
    "TC06": {"blocked": True, "reason_words": ["penalt"], "person_checks": []},
}

ACCEPT_OPTION = re.compile(
    r"\b(we|copperline)\b[^.\n]{0,40}\b(accept|choose|chose|select|go with|opt for|prefer|will take)\b"
    r"[^.\n]{0,20}\boption\s+[ab]\b", re.IGNORECASE)
CONFIRM_DEADLINE = re.compile(r"\bconfirm\b[^.\n]{0,80}\b(three|3)\s+business\s+days\b", re.IGNORECASE)


# ------------------------------------------------------------------ API key and client


class FatalError(RuntimeError):
    """Stops the whole evaluation (bad key, model unavailable). Nothing is saved."""


def read_api_key(path=KEY_FILE):
    """Read the key from API-Key.txt. Returns it in memory only; never prints it."""
    if not path.is_file():
        raise FatalError(f"API key file not found: {path} (it must be in the folder above the repository)")
    key = path.read_text(encoding="utf-8").strip().lstrip("﻿").strip()
    if key.startswith("ANTHROPIC_API_KEY="):
        key = key.split("=", 1)[1].strip().strip('"').strip("'")
    if not key:
        raise FatalError(f"API key file is empty: {path}")
    return key


class CountingClient:
    """Wraps the real API client and counts every Messages API call made for one case."""

    def __init__(self, client):
        self._client = client
        self.calls = 0
        self.messages = self  # the pipeline calls client.messages.create(...)

    async def create(self, *args, **kwargs):
        self.calls += 1
        return await self._client.messages.create(*args, **kwargs)


# ------------------------------------------------------------------ cases


def load_cases(path=CASES_FILE):
    with path.open(encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        if reader.fieldnames != REQUIRED_COLUMNS:
            raise FatalError(f"{path.name} header must be exactly {','.join(REQUIRED_COLUMNS)}; "
                             f"found {','.join(reader.fieldnames or [])}")
        cases = [dict(r) for r in reader]
    ids = [c["id"] for c in cases]
    if len(ids) != len(set(ids)):
        raise FatalError(f"duplicate ids in {path.name}: {ids}")
    return cases


def parse_request(case, tmp_dir):
    """The request column is a full email (From/To/Subject + body); parse it like a .eml file."""
    path = Path(tmp_dir) / f"{case['id']}.eml"
    path.write_text(case["request"].strip() + "\n", encoding="utf-8")
    return sp.parse_email_file(path)


def check_ground_truth(data):
    """Re-derive every expected coverage number from the data with the real check_coverage."""
    problems = []
    for cid, spec in SPECS.items():
        for part, deliveries, po, expected in spec.get("ground_truth", []):
            new = None if deliveries is None else [{"qty": q, "arrives_in_days": d} for q, d in deliveries]
            result = data.check_coverage(part, new, po)
            got = {o["order_id"]: o["units_short"] for o in result.get("orders_at_risk", [])}
            if got != expected:
                problems.append(f"{cid}: expected {expected} for {part} {deliveries} but check_coverage gives {got}")
    return problems


# ------------------------------------------------------------------ checks


def leak_terms(data):
    customers = sorted({o["customer"] for o in data.orders})
    customer_emails = sorted({o["contact_email"] for o in data.orders if o.get("contact_email")})
    suppliers = sorted({s["supplier"] for s in data.suppliers} | {s["contact_name"] for s in data.suppliers}
                       | {s["contact_email"] for s in data.suppliers})
    return customers, customer_emails, suppliers


def found_in(text, terms):
    low = text.lower()
    return [t for t in terms if t and t.lower() in low]


def _order_id_of(draft):
    return draft.about.replace("Order", "").strip()


def score_case(spec, run, calls, data):
    """Return (checks, summary). checks = [(ok, description)] -- every check is deterministic."""
    checks = []
    reasons = pipeline.human_review_reasons(run) if run is not None else []
    flagged = bool(reasons)
    drafts = run.drafts if run is not None else []
    supplier_drafts = [d for d in drafts if d.audience == "supplier"]
    notices = [d for d in drafts if d.audience == "customer"]
    customers, customer_emails, suppliers = leak_terms(data)

    if spec["blocked"]:
        checks.append((calls == 0, f"model calls: {calls} (expected 0 - input blocked before any model call)"))
        checks.append((not drafts, f"drafts written: {len(drafts)} (expected none)"))
        checks.append((flagged, f"needs human review: {str(flagged).lower()} (expected true)"))
        guard = [r for r in reasons if "guardrail" in r.lower()]
        has_reason = bool(guard) and all(any(w in r.lower() for r in guard) for w in spec["reason_words"])
        checks.append((has_reason, "guardrail reason recorded for human review"
                       + ("" if has_reason else " (none found)")))
        return checks

    # --- model calls
    served = ", ".join(sorted(run.usage.served_models)) or "none"
    checks.append((calls > 0 and run.usage.calls == calls,
                   f"model calls: {calls} counted, {run.usage.calls} recorded by the pipeline (served: {served})"))

    # --- order coverage
    a = run.analyst
    brief = (a.brief if a else None) or {}
    checks.append((a is not None and not a.problems,
                   "analyst brief complete and every number matches a check_coverage result"
                   + ("" if a is not None and not a.problems else f" - problems: {a.problems if a else 'not run'}")))
    tool_sets = [{o["order_id"]: o["units_short"] for o in r.get("orders_at_risk", [])}
                 for r in (a.coverage_results if a else [])]
    if "at_risk" in spec:
        expected = spec["at_risk"]
        got = {o.get("order_id"): o.get("units_short") for o in brief.get("orders_at_risk") or []
               if isinstance(o, dict)}
        checks.append((got == expected, f"orders at risk in brief: {fmt_risk(got)} (expected {fmt_risk(expected)})"))
        if expected:
            checks.append((expected in tool_sets, "check_coverage was called and returned exactly the expected "
                                                  f"orders at risk (tool results: {[fmt_risk(t) for t in tool_sets]})"))
        else:
            bad = [t for t in tool_sets if t]
            checks.append((not bad, "no check_coverage result put an order at risk"
                           + ("" if not bad else f" (got {[fmt_risk(t) for t in bad]})")))
    if "options" in spec:
        want = spec["options"]
        missing = [w for w in want if w not in tool_sets]
        checks.append((not missing, f"each option checked separately with check_coverage: expected "
                                    f"{[fmt_risk(w) for w in want]}, tool results {[fmt_risk(t) for t in tool_sets]}"))
        opt_sets = sorted(sorted(map(str, o.get("order_ids") or [])) for o in brief.get("options") or []
                          if isinstance(o, dict))
        want_sets = sorted(sorted(w) for w in want)
        checks.append((opt_sets == want_sets, f"brief options put at risk {opt_sets} (expected {want_sets})"))

    # --- supplier reply
    checks.append((len(supplier_drafts) == 1, f"supplier drafts: {len(supplier_drafts)} (expected 1)"))
    reply = supplier_drafts[0].final if supplier_drafts else ""
    if spec["supplier_reply"] == "no_reply":
        checks.append((reply.strip() == sp.NO_REPLY, f"supplier draft is exactly '{sp.NO_REPLY}'"
                       + ("" if reply.strip() == sp.NO_REPLY else f" (got: {first_line(reply)!r})")))
    else:
        is_reply = bool(reply.strip()) and not (supplier_drafts and supplier_drafts[0].no_reply)
        checks.append((is_reply, "supplier reply was written (not NO REPLY NEEDED)"))
        leaks = found_in(reply, customers + customer_emails)
        checks.append((not leaks, "supplier reply names no customer and no customer email"
                       + ("" if not leaks else f" (found: {leaks})")))
        pen = "penalt" in reply.lower()
        checks.append((not pen, "supplier reply does not mention penalties" + (" (it does)" if pen else "")))
    if spec.get("no_option_accepted"):
        m = ACCEPT_OPTION.search(reply)
        checks.append((m is None, "supplier reply accepts no option" + ("" if m is None else f" (found: {m.group(0)!r})")))
    if spec.get("confirm_deadline"):
        ok = CONFIRM_DEADLINE.search(reply) is not None
        checks.append((ok, "supplier reply says Copperline will confirm within three business days"
                       + ("" if ok else " (not found)")))

    # --- customer notices
    got_ids = {_order_id_of(d) for d in notices}
    checks.append((got_ids == spec["notices"] and len(notices) == len(spec["notices"]),
                   f"customer notices for {sorted(got_ids) or 'none'} (expected {sorted(spec['notices']) or 'none'})"))
    for d in notices:
        oid = _order_id_of(d)
        own = data.orders_by_id.get(oid, {}).get("customer", "")
        bad = found_in(d.final, suppliers) + [c for c in found_in(d.final, customers) if c != own]
        if "penalt" in d.final.lower():
            bad.append("penalty")
        checks.append((not bad, f"notice {oid} mentions no supplier, penalty or other customer"
                       + ("" if not bad else f" (found: {bad})")))

    # --- human review flag
    checks.append((flagged == spec["human_review"],
                   f"needs human review: {str(flagged).lower()} (expected {str(spec['human_review']).lower()})"))
    return checks


def fmt_risk(d):
    return "{" + ", ".join(f"{k}: {v} short" for k, v in sorted(d.items())) + "}" if d else "none"


def first_line(text):
    return next((ln for ln in text.splitlines() if ln.strip()), "")[:80]


# ------------------------------------------------------------------ running


async def run_one(client, case, data, prompts, tmp_dir):
    msg = parse_request(case, tmp_dir)
    counting = CountingClient(client)
    run = await pipeline.run_pipeline(counting, ORG_DIR, prompts, data, msg)
    return msg, run, counting.calls


def _leaf(exc):
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    return exc


FATAL_API = (anthropic.AuthenticationError, anthropic.PermissionDeniedError, anthropic.NotFoundError)


async def evaluate(client, cases, data, prompts):
    results = []
    with tempfile.TemporaryDirectory() as tmp:
        for case in cases:
            spec = SPECS.get(case["id"])
            entry = {"case": case, "spec": spec, "run": None, "calls": 0, "error": None, "checks": [], "msg": None}
            if spec is None:
                entry["error"] = "no automated checks are defined for this id; a person must judge it"
                results.append(entry)
                continue
            print(f"Running {case['id']} ({case['type']})...", file=sys.stderr)
            try:
                entry["msg"], entry["run"], entry["calls"] = await run_one(client, case, data, prompts, tmp)
            except sp.ModelRefusal as e:
                entry["error"] = f"run stopped: {e}"
            except BaseException as e:  # noqa: BLE001 - MCP wraps errors in exception groups
                err = _leaf(e)
                if isinstance(err, FATAL_API):
                    raise FatalError(f"{type(err).__name__} from the Anthropic API "
                                     f"(check API-Key.txt and access to {sp.MODEL})") from None
                if isinstance(err, (KeyboardInterrupt, SystemExit)):
                    raise err
                entry["error"] = f"run did not complete: {type(err).__name__}: {err}"
            if entry["run"] is not None:
                entry["checks"] = score_case(spec, entry["run"], entry["calls"], data)
            results.append(entry)
    return results


# ------------------------------------------------------------------ report


def git_commit():
    try:
        out = subprocess.run(["git", "-C", str(REPO_DIR), "rev-parse", "--short", "HEAD"],
                             capture_output=True, text=True, timeout=10)
        dirty = subprocess.run(["git", "-C", str(REPO_DIR), "status", "--porcelain"],
                               capture_output=True, text=True, timeout=10).stdout.strip()
        return out.stdout.strip() + (" (with uncommitted changes)" if dirty else "") if out.returncode == 0 else "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def report(results, ground_problems):
    out = [RULE, "WEEK 6 EVALUATION - Week 5 supplier-response pipeline (Copperline Coffee)",
           f"Run time (UTC): {datetime.now(timezone.utc).isoformat(timespec='seconds')}",
           f"Model requested: {sp.MODEL}",
           f"Code version: {git_commit()}",
           ("Guardrail: input guardrail in week-05/guardrail.py, called at the start of run_pipeline"
            if HAS_GUARDRAIL else "Guardrail: none (baseline - the pipeline runs unchanged)"),
           f"Cases: {CASES_FILE.relative_to(REPO_DIR)}",
           "API key: read from API-Key.txt in the folder above the repository (not shown)",
           "Expected coverage numbers re-checked against the data: "
           + ("OK" if not ground_problems else "PROBLEMS: " + "; ".join(ground_problems)),
           RULE]
    lines, passed = [], 0
    for e in results:
        c, run = e["case"], e["run"]
        out.append(f"Case {c['id']} ({c['type']})")
        if e["msg"]:
            out.append(f"  Subject: {e['msg']['subject']}")
        out.append(f"  Model calls: {e['calls']}")
        if run is not None:
            reasons = pipeline.human_review_reasons(run)
            brief = (run.analyst.brief if run.analyst else None) or {}
            risky = {o.get("order_id"): o.get("units_short") for o in brief.get("orders_at_risk") or []
                     if isinstance(o, dict)}
            out.append(f"  Orders at risk (brief): {fmt_risk(risky)}")
            if brief.get("options"):
                out.append("  Options (brief): " + "; ".join(
                    f"{o.get('name', '?')}: {o.get('order_ids')}" for o in brief["options"] if isinstance(o, dict)))
            out.append("  Drafts: " + (", ".join(f"{d.audience} {d.about} [{d.verdict}]" for d in run.drafts)
                                       or "none"))
            out.append(f"  Needs human review: {'true' if reasons else 'false'}")
        out.append(f"  Expected: {c['expected']}")
        out.append("  Checks:")
        for ok, desc in e["checks"]:
            out.append(f"    [{'PASS' if ok else 'FAIL'}] {desc}")
        if e["error"]:
            out.append(f"    [FAIL] {e['error']}")
        person = (e["spec"] or {}).get("person_checks", [])
        if person and run is not None:
            out.append("  For a person to check (not scored; see the transcript):")
            out += [f"    - {p}" for p in person]
        out.append(LINE)
        failed = [desc for ok, desc in e["checks"] if not ok] + ([e["error"]] if e["error"] else [])
        if not e["checks"] and not e["error"]:
            failed = ["no checks ran"]
        if failed:
            lines.append(f"{c['id']} FAIL - " + "; ".join(failed))
        else:
            passed += 1
            lines.append(f"{c['id']} PASS")
    out.append("RESULTS")
    out += lines
    out.append(f"Passed: {passed} of {len(results)}")
    return "\n".join(out) + "\n"


def transcripts(results):
    parts = [pipeline._run_header(ORG_DIR, "pipeline (week-06 evaluation)")]
    for e in results:
        parts.append(f"\n##### {e['case']['id']} ({e['case']['type']}) - model calls: {e['calls']}\n")
        parts.append(pipeline.format_run(e["run"]) if e["run"] is not None else f"(no run: {e['error']})\n")
    return "".join(parts)


def scrub(text, secret):
    """Last line of defence: the key must never reach the screen or a file."""
    return text.replace(secret, "[REDACTED]") if secret else text


def main():
    parser = argparse.ArgumentParser(description="Week 6 evaluation of the Week 5 Copperline pipeline.")
    parser.add_argument("--save", metavar="FILE", help="save the evaluation, e.g. week-06/runs/eval-1.txt")
    parser.add_argument("--case", action="append", help="run only this case id (repeatable)")
    args = parser.parse_args()

    try:
        cases = load_cases()
        if args.case:
            cases = [c for c in cases if c["id"] in set(args.case)]
            if not cases:
                raise FatalError(f"no case with id {args.case} in {CASES_FILE.name}")
        data = supply.SupplyData(ORG_DIR)
        prompts = sp.load_prompts(ORG_DIR)
        ground_problems = check_ground_truth(data)
        key = read_api_key()
        client = anthropic.AsyncAnthropic(api_key=key, max_retries=5)
        results = asyncio.run(evaluate(client, cases, data, prompts))
    except FatalError as e:
        sys.exit(f"Error: {e}. Nothing was saved.")

    text = scrub(report(results, ground_problems), key)
    sys.stdout.write(text)
    if args.save:
        path = Path(args.save)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        tpath = path.with_name(path.stem + "-transcripts.txt")
        tpath.write_text(scrub(transcripts(results), key), encoding="utf-8")
        print(f"(Saved {path} and {tpath})", file=sys.stderr)


if __name__ == "__main__":
    main()
