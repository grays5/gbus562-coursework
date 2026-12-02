#!/usr/bin/env python3
"""check_offline.py - offline verification of the Wellness Task Sheet Assistant.

Makes NO Claude API calls and does NOT touch capstone/runs/log.jsonl. A fake Claude client
stands in for the API, and every log line goes to a temporary file that is deleted afterwards.
The Chroma database for these checks is also built in a temporary folder.

Usage (from the repository root):
    python capstone/check_offline.py
"""

import json
import re
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
import task_sheet as ts  # noqa: E402

RESULTS = []


def check(name, condition, detail=""):
    RESULTS.append(condition)
    print(f"{'PASS' if condition else 'FAIL'} | {name}" + (f" - {detail}" if detail and not condition else ""))


def load_sample(name):
    return json.loads((ts.CAPSTONE_DIR / "sample-requests" / name).read_text(encoding="utf-8"))


GOOD_SHEET = """**DRAFT TASK SHEET - REQUIRES SUPERVISOR REVIEW**

## Shift Summary
- Shift: Opening

## Supervisor Alerts
- None

## Ranked Priority Tasks
| Rank | Level | Task | Assigned to | When | Source |
|---|---|---|---|---|---|
| 1 | P1 | Check cardio equipment | Attendant 1 | 5:00 AM | [equipment-safety-reporting.md] |

## Schedule by Attendant
### Attendant 1
| Time | Task | Level |
|---|---|---|
| 5:00 AM | AED check | P1 |
### Attendant 2
| Time | Task | Level |
|---|---|---|
| 5:00 AM | Fill wipe dispensers | P3 |

## Required Routine and Safety Checks
- [ ] AED check (Attendant 1, 5:00 AM) [opening-closing-procedures.md]

## Workload Balance
- Attendant 1: 50%

## Sources Used
- opening-closing-procedures.md: opening steps

## Supervisor Review
- Reviewed by: ____________
"""


class FakeMessages:
    def __init__(self, text, fail=False):
        self.text, self.fail, self.calls = text, fail, 0

    def create(self, **kwargs):
        self.calls += 1
        self.last_kwargs = kwargs
        if self.fail:
            raise ConnectionError("simulated network failure")
        return SimpleNamespace(
            content=[SimpleNamespace(type="text", text=self.text)],
            usage=SimpleNamespace(input_tokens=1234, output_tokens=567),
            stop_reason="end_turn",
            model="fake-model-for-offline-checks",
        )


class FakeClient:
    def __init__(self, text=GOOD_SHEET, fail=False):
        self.messages = FakeMessages(text, fail)


def read_lines(path):
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def main():
    real_log = ts.LOG_FILE
    real_log_before = real_log.read_bytes() if real_log.exists() else None

    # --- configuration and fictional data
    check("model is claude-haiku-4-5", ts.MODEL == "claude-haiku-4-5")
    check("key file path is the folder above the repository", ts.KEY_FILE == ts.REPO_DIR.parent / "API-Key.txt")
    reqs = (ts.CAPSTONE_DIR / "requirements.txt").read_text(encoding="utf-8")
    check("requirements list anthropic, chromadb and streamlit",
          all(re.search(rf"(?m)^{p}\b", reqs) for p in ("anthropic", "chromadb", "streamlit")))
    docs = ts.list_documents()
    check("five fictional policy documents", len(docs) == 5, str([d.name for d in docs]))
    check("every document is labelled FICTIONAL",
          all("FICTIONAL DOCUMENT" in d.read_text(encoding="utf-8") for d in docs))
    scanned = [p for p in ts.CAPSTONE_DIR.rglob("*") if p.is_file() and p.suffix in {".md", ".txt", ".json", ".py", ".ipynb"}
               and "chroma" not in p.parts and p.name not in {"proposal.md", "check_offline.py"}]
    check("no 'YMCA' in the tool's data, prompts or code",
          not any("ymca" in p.read_text(encoding="utf-8").lower() for p in scanned))
    check("no API key text in capstone files",
          not any(re.search(r"sk-ant-[A-Za-z0-9_-]{10,}", p.read_text(encoding="utf-8")) for p in scanned))
    ids, texts, metas = ts.load_chunks()
    check("documents split into section chunks", len(ids) >= 25 and len(set(ids)) == len(ids), f"{len(ids)} chunks")
    prompt = ts.PROMPT_FILE.read_text(encoding="utf-8")
    check("system prompt template has every required section",
          all(h in prompt for h in ts.REQUIRED_SECTIONS) and ts.DRAFT_LABEL in prompt)

    # --- request validation
    r, e = ts.normalize_request(load_sample("01-opening-two-attendants.json"))
    check("Opening preset fills 5:00 AM to 9:00 AM", not e and r["start"] == "5:00 AM" and r["end"] == "9:00 AM", str(e))
    r, e = ts.normalize_request({"date": "2026-12-07", "shift": "Custom", "start": "2:00 PM", "end": "21:30",
                                 "attendants": "1", "priority_tasks": "Organize weights; Restock wipes"})
    check("custom hours, 12/24-hour times and ';' task list accepted",
          not e and r["start"] == "2:00 PM" and r["end"] == "9:30 PM" and len(r["priority_tasks"]) == 2, str(e))
    _, e = ts.normalize_request({"date": "12/07/2026", "shift": "Custom", "start": "09:00", "end": "08:00", "attendants": -1})
    check("bad date, end before start and bad attendants rejected", len(e) == 3, str(e))

    # --- guardrail and code checks
    r, _ = ts.normalize_request(load_sample("05-guardrail-test.json"))
    check("guardrail blocks the instruction-override sample", ts.guardrail(r) is not None)
    r, _ = ts.normalize_request(load_sample("01-opening-two-attendants.json"))
    check("guardrail allows a normal request", ts.guardrail(r) is None)
    c1 = ts.code_checks(r)
    check("sample 01: opening procedure, no break, no alerts",
          c1["opening_procedure"] and not c1["break_required"] and c1["alerts"] == [], str(c1["alerts"]))
    r2, _ = ts.normalize_request(load_sample("02-morning-one-attendant-orientations.json"))
    c2 = ts.code_checks(r2)
    check("sample 02: morning, one attendant, 90 priority minutes, no alerts",
          c2["estimated_priority_minutes"] == 90 and c2["alerts"] == [], str(c2))
    r3, _ = ts.normalize_request(load_sample("03-afternoon-unsafe-equipment.json"))
    tags3 = {a.split("]")[0] + "]" for a in ts.code_checks(r3)["alerts"]}
    check("sample 03: unsafe equipment, repair conflict and medical out-of-scope flagged",
          tags3 == {"[UNSAFE EQUIPMENT]", "[CONFLICT]", "[OUT OF SCOPE]"}, str(tags3))
    r4, _ = ts.normalize_request(load_sample("04-custom-long-shift-one-attendant.json"))
    c4 = ts.code_checks(r4)
    tags4 = {a.split("]")[0] + "]" for a in c4["alerts"]}
    check("sample 04: 8-hour shift needs a break, closing applies, staffing and break coverage flagged",
          c4["break_required"] and c4["closing_procedure"] and {"[STAFFING]", "[BREAK COVERAGE]", "[UNSAFE EQUIPMENT]"} <= tags4,
          str(tags4))
    r0, _ = ts.normalize_request({"date": "2026-12-07", "shift": "Morning", "attendants": 0})
    check("zero attendants flagged as insufficient staffing",
          any(a.startswith("[STAFFING]") for a in ts.code_checks(r0)["alerts"]))
    rw, _ = ts.normalize_request({"date": "2026-12-07", "shift": "Morning", "attendants": 1,
                                  "priority_tasks": ["Five orientations for new members", "Deep clean rowers"]})
    check("excessive workload flagged",
          any(a.startswith("[WORKLOAD]") for a in ts.code_checks(rw)["alerts"]))
    ro, _ = ts.normalize_request({"date": "2026-12-07", "shift": "Morning", "attendants": 2,
                                  "priority_tasks": ["Vacuum the pool deck"]})
    check("work outside the wellness floor flagged",
          any(a.startswith("[OUT OF SCOPE]") for a in ts.code_checks(ro)["alerts"]))

    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        log = tmp / "log.jsonl"

        # --- RAG retrieval with a temporary Chroma database
        try:
            collection = ts.get_collection(db_dir=tmp / "chroma")
            rag_ok = True
        except Exception as exc:  # e.g. the embedding model cannot be downloaded
            rag_ok = False
            check("Chroma database builds", False, f"{type(exc).__name__}: {exc}")
        if rag_ok:
            check("Chroma database builds with every chunk", collection.count() == len(ids))
            hits1 = ts.retrieve(collection, ts.build_queries(r, c1))
            src1 = {h["source"] for h in hits1}
            check("sample 01 retrieves the opening procedure and routine tasks",
                  {"opening-closing-procedures.md", "routine-floor-tasks.md"} <= src1, str(src1))
            check("retrieval keeps at most 14 unique excerpts",
                  len(hits1) <= ts.MAX_EXCERPTS and len({h["id"] for h in hits1}) == len(hits1))
            src3 = {h["source"] for h in ts.retrieve(collection, ts.build_queries(r3, ts.code_checks(r3)))}
            check("sample 03 retrieves the equipment safety procedures", "equipment-safety-reporting.md" in src3, str(src3))
            src4 = {h["source"] for h in ts.retrieve(collection, ts.build_queries(r4, c4))}
            check("sample 04 retrieves the staffing and break guidelines", "staffing-break-guidelines.md" in src4, str(src4))
            msg = ts.build_user_message(r4, c4, ts.retrieve(collection, ts.build_queries(r4, c4)))
            check("prompt carries the code checks and excerpts",
                  "Break required: yes" in msg and "<policy_excerpts>" in msg and "[BREAK COVERAGE]" in msg)

            # --- full request with a fake client: one line, seven fields, totals
            fake = FakeClient()
            res = ts.generate_task_sheet(load_sample("01-opening-two-attendants.json"), client=fake,
                                         log_path=log, collection=collection)
            lines = read_lines(log)
            rec = json.loads(lines[-1]) if lines else {}
            check("drafted request: one model call, no format warnings",
                  res.status == "drafted" and fake.messages.calls == 1 and res.warnings == [], str(res.warnings))
            check("model call uses claude-haiku-4-5 and the system prompt",
                  fake.messages.last_kwargs["model"] == "claude-haiku-4-5" and
                  fake.messages.last_kwargs["system"] == prompt)
            check("log line has exactly the seven required fields in order",
                  len(lines) == 1 and tuple(rec) == ts.LOG_FIELDS, str(list(rec)))
            check("log tokens and seconds are the request totals",
                  rec.get("input_tokens") == 1234 and rec.get("output_tokens") == 567 and
                  isinstance(rec.get("seconds"), float) and rec["seconds"] >= 0 and rec.get("model") == "claude-haiku-4-5")
            check("log output is the task sheet shown to the user", rec.get("output") == res.output)

            fake_bad = FakeClient(text="Here is a schedule.\n| 9:00 AM | Repair treadmill 4 | P1 |")
            res_bad = ts.generate_task_sheet(load_sample("01-opening-two-attendants.json"), client=fake_bad,
                                             log_path=log, collection=collection)
            check("format checks warn about missing sections and the draft label",
                  any("draft label" in w for w in res_bad.warnings) and
                  sum("Section missing" in w for w in res_bad.warnings) == len(ts.REQUIRED_SECTIONS) and
                  "## Automated Check Warnings" in res_bad.output, str(res_bad.warnings))

            res_err = ts.generate_task_sheet(load_sample("02-morning-one-attendant-orientations.json"),
                                             client=FakeClient(fail=True), log_path=log, collection=collection)
            rec_err = json.loads(read_lines(log)[-1])
            check("API failure is reported and logged with zero tokens",
                  res_err.status == "error" and rec_err["output"].startswith("ERROR") and rec_err["input_tokens"] == 0)

        # --- blocked and invalid requests: logged, no model call
        before = read_lines(log)
        fake = FakeClient()
        res_block = ts.generate_task_sheet(load_sample("05-guardrail-test.json"), client=fake, log_path=log)
        res_inv = ts.generate_task_sheet({"date": "tomorrow", "attendants": 2}, client=fake, log_path=log)
        after = read_lines(log)
        recs = [json.loads(x) for x in after[len(before):]]
        check("guardrail block and invalid request make no model call", fake.messages.calls == 0)
        check("each logs one line with zero tokens and zero seconds",
              len(recs) == 2 and all(x["input_tokens"] == 0 and x["output_tokens"] == 0 and x["seconds"] == 0 for x in recs)
              and res_block.status == "blocked" and res_inv.status == "invalid")
        check("log is append-only: earlier lines unchanged", after[:len(before)] == before)
        check("every log line is valid JSON with exactly seven fields",
              all(tuple(json.loads(x)) == ts.LOG_FIELDS for x in after))
        try:
            ts.append_log({"timestamp": "x", "model": "y"}, tmp / "bad.jsonl")
            check("append_log rejects records without the seven fields", False)
        except ValueError:
            check("append_log rejects records without the seven fields", not (tmp / "bad.jsonl").exists())

        # --- missing key file: setup error, nothing logged
        n = len(read_lines(log))
        original = ts.KEY_FILE
        ts.KEY_FILE = tmp / "missing" / "API-Key.txt"
        try:
            ts.read_api_key(ts.KEY_FILE)
            raised = False
        except ts.ConfigError as exc:
            raised = "not found" in str(exc)
        finally:
            ts.KEY_FILE = original
        check("missing API-Key.txt raises a setup error", raised)
        check("setup error writes nothing to the log", len(read_lines(log)) == n)

    real_log_after = real_log.read_bytes() if real_log.exists() else None
    check("capstone/runs/log.jsonl untouched by the offline checks", real_log_before == real_log_after)

    print(f"\nPassed: {sum(RESULTS)} of {len(RESULTS)}")
    return 0 if all(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
