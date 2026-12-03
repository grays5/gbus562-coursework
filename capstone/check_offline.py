#!/usr/bin/env python3
"""check_offline.py - offline verification of the Wellness Task Sheet Assistant.

Makes NO Claude API calls and does NOT touch capstone/runs/log.jsonl. A fake Claude client
stands in for the API, and every log line goes to a temporary file that is deleted afterwards.
The Chroma database for these checks is also built in a temporary folder.

Usage (from the repository root):
    python capstone/check_offline.py
"""

import hashlib
import json
import re
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
import schedule_checks as sc  # noqa: E402
import task_sheet as ts  # noqa: E402

RESULTS = []


def check(name, condition, detail=""):
    RESULTS.append(condition)
    print(f"{'PASS' if condition else 'FAIL'} | {name}" + (f" - {detail}" if detail and not condition else ""))


def load_sample(name):
    return json.loads((ts.CAPSTONE_DIR / "sample-requests" / name).read_text(encoding="utf-8"))


# Hand-written TEST FIXTURES (not model output). Each follows every scheduling rule, so the
# validator must find no problems in them; the regression tests then break one rule at a time.

GOOD_SHEET = """**DRAFT TASK SHEET - REQUIRES SUPERVISOR REVIEW**

## Shift Summary
- Facility: Oakridge Wellness Center, wellness and fitness floor
- Date: 2026-12-07
- Shift: 5:00 AM to 9:00 AM (4 hours)
- Staffing: 2 attendants: Attendant 1, Attendant 2
- Procedures: opening

## Supervisor Alerts
None

## Ranked Priority Tasks
| Rank | Level | Task | Assigned to | Start | End | Source |
|---|---|---|---|---|---|---|
| 1 | P1 | Check AED cabinet | Attendant 1 | 5:00 AM | 5:10 AM | [opening-closing-procedures.md] |
| 2 | P1 | Check all cardio equipment | Attendant 1, Attendant 2 | 5:00 AM | 5:30 AM | [equipment-safety-reporting.md] |
| 3 | P2 | Restock cleaning wipes at every station | Attendant 2 | 5:20 AM | 5:30 AM | [routine-floor-tasks.md] |

## Schedule by Attendant
### Attendant 1
| Start | End | Task | Level |
|---|---|---|---|
| 5:00 AM | 5:10 AM | Check AED cabinet and first aid kit | P1 |
| 5:10 AM | 5:30 AM | Check cardio equipment: treadmills | P1 |
| 5:30 AM | 5:40 AM | Floor walk | P3 |
| 6:30 AM | 6:45 AM | Wipe-down of high-touch surfaces | P3 |
| 7:30 AM | 7:40 AM | Floor walk | P3 |
| 8:45 AM | 9:00 AM | Shift Handoff Note | P3 |

### Attendant 2
| Start | End | Task | Level |
|---|---|---|---|
| 5:00 AM | 5:20 AM | Check cardio equipment: ellipticals and bikes | P1 |
| 5:20 AM | 5:30 AM | Restock cleaning wipes at every station | P2 |
| 6:30 AM | 6:40 AM | Floor walk | P3 |
| 7:00 AM | 7:30 AM | Detailed zone clean: Zone A cardio row | P3 |
| 8:00 AM | 8:10 AM | Floor walk | P3 |
| 8:10 AM | 8:25 AM | Organizing round | P3 |

## Required Routine and Safety Checks
- [ ] AED check (Attendant 1, 5:00 AM) [opening-closing-procedures.md]

## Workload Balance
- Attendant 1: 80 minutes scheduled, 33% of shift time, 46% of all scheduled task time - opening safety checks
- Attendant 2: 95 minutes scheduled, 40% of shift time, 54% of all scheduled task time - cardio checks and zone clean

## Sources Used
- opening-closing-procedures.md: opening steps

## Supervisor Review
- Reviewed by: ____________
- Changes made: ____________
- Approved for use (yes/no): ____________ Date/time: ____________
"""

# Sample 02 (the request behind the failed run): one attendant, orientations at 10:00 and 11:30 AM.
GOOD_MORNING = """**DRAFT TASK SHEET - REQUIRES SUPERVISOR REVIEW**

## Shift Summary
- Facility: Oakridge Wellness Center, wellness and fitness floor
- Date: 2026-12-07
- Shift: 9:00 AM to 1:00 PM (4 hours)
- Staffing: 1 attendant: Attendant 1
- Procedures: none

## Supervisor Alerts
None

## Ranked Priority Tasks
| Rank | Level | Task | Assigned to | Start | End | Source |
|---|---|---|---|---|---|---|
| 1 | P2 | Equipment orientation for a new member | Attendant 1 | 10:00 AM | 10:30 AM | [equipment-safety-reporting.md] |
| 2 | P2 | Equipment orientation for a new member | Attendant 1 | 11:30 AM | 12:00 PM | [equipment-safety-reporting.md] |
| 3 | P2 | Organize the dumbbell rack | Attendant 1 | 12:10 PM | 12:40 PM | [routine-floor-tasks.md] |

## Schedule by Attendant
### Attendant 1
| Start | End | Task | Level |
|---|---|---|---|
| 9:00 AM | 9:10 AM | Floor walk | P3 |
| 9:10 AM | 9:25 AM | Wipe-down of high-touch surfaces | P3 |
| 9:25 AM | 9:35 AM | Restocking check | P3 |
| 10:00 AM | 10:30 AM | Equipment orientation for a new member | P2 |
| 10:30 AM | 10:40 AM | Floor walk | P3 |
| 10:40 AM | 11:10 AM | Detailed zone clean: Zone B selectorized machines | P3 |
| 11:10 AM | 11:20 AM | Floor walk | P3 |
| 11:30 AM | 12:00 PM | Equipment orientation for a new member | P2 |
| 12:00 PM | 12:10 PM | Floor walk | P3 |
| 12:10 PM | 12:40 PM | Organize the dumbbell rack | P2 |
| 12:45 PM | 1:00 PM | Shift Handoff Note | P3 |

## Required Routine and Safety Checks
- [ ] Floor walk (Attendant 1, 9:00 AM) [routine-floor-tasks.md]

## Workload Balance
- Attendant 1: 200 minutes scheduled, 83% of shift time, 100% of all scheduled task time - two orientations (60 minutes) and routine tasks

## Sources Used
- task-priority-guidelines.md: orientation spacing

## Supervisor Review
- Reviewed by: ____________
- Changes made: ____________
- Approved for use (yes/no): ____________ Date/time: ____________
"""

ORIGINAL_LOG_SHA256 = "c6aef03994e6991a85ed60f03ccc69043f465363fcf1be8e4b8e0244264885eb"
FAILED_RUN_TIMESTAMP = "2026-12-02T16:02:00+00:00"


def tags(warnings):
    return {w.split("]")[0] + "]" for w in warnings if w.startswith("[")}


def warnings_for(sheet, sample_name):
    request, _ = ts.normalize_request(load_sample(sample_name))
    return ts.check_output(ts.sanitize_markdown(sheet), request, ts.code_checks(request))


def logged_runs():
    """The 10 original runs, read only."""
    return [json.loads(x) for x in ts.LOG_FILE.read_text(encoding="utf-8").splitlines() if x.strip()]


def regression_checks():
    print("\n--- regression checks for the problems found in live testing (no API calls)")
    # policy and prompt changes
    rt = (ts.DOCS_DIR / "routine-floor-tasks.md").read_text(encoding="utf-8")
    pg = (ts.DOCS_DIR / "task-priority-guidelines.md").read_text(encoding="utf-8")
    check("policy: floor walk takes 10 minutes and one starts in every 60-minute period",
          "A floor walk takes 10 minutes" in rt and "every 60-minute period" in rt)
    check("policy: orientations at least 60 minutes apart, 10:00 and 11:30 AM allowed, two take 60 minutes",
          "at least 60 minutes apart" in pg and "11:30 AM are allowed" in pg and "Two orientations take 60 minutes" in pg)
    check("policy: workload minutes and percentages are defined", "percent of shift time" in pg and "share of all scheduled task time" in pg)
    prompt = ts.PROMPT_FILE.read_text(encoding="utf-8")
    check("prompt: separate Start and End columns, no overlaps, no tilde, fixed workload line",
          "| Start | End | Task | Level |" in prompt and "must never overlap" in prompt
          and "Never use the tilde" in prompt and "N minutes scheduled, N% of shift time" in prompt)

    # code facts given to the model
    r2, _ = ts.normalize_request(load_sample("02-morning-one-attendant-orientations.json"))
    c2 = ts.code_checks(r2)
    check("code: orientations requested at 10:00 and 11:30 AM, 2 x 30 minutes, no alert",
          c2["orientation_times"] == [600, 690] and c2["orientations_requested"] == 2 and c2["alerts"] == []
          and [b["minutes"] for b in c2["task_breakdown"]] == [30, 30, 30], str(c2["task_breakdown"]))
    msg = ts.build_user_message(r2, c2, [])
    check("prompt facts: per-task minutes, 90 minutes apart, floor walk periods",
          "1 orientation(s) x 30 min = 30 min, requested start 10:00 AM" in msg
          and "10:00 AM and 11:30 AM are 90 minutes apart" in msg
          and "Floor walk periods (one floor walk must start in each): 9:00 AM to 10:00 AM; 10:00 AM to 11:00 AM; "
              "11:00 AM to 12:00 PM; 12:00 PM to 1:00 PM" in msg)
    close, _ = ts.normalize_request({"date": "2026-12-07", "shift": "Morning", "attendants": 1,
                                     "priority_tasks": ["Orientation at 10:00 AM", "Orientation at 10:30 AM"]})
    check("code: orientations 30 minutes apart with one attendant raise a WORKLOAD alert",
          any("less than 60 minutes apart" in a for a in ts.code_checks(close)["alerts"]))
    outside, _ = ts.normalize_request({"date": "2026-12-07", "shift": "Morning", "attendants": 1,
                                       "priority_tasks": ["Orientation at 3:00 PM"]})
    check("code: orientation requested outside the shift raises a CONFLICT alert",
          any(a.startswith("[CONFLICT]") for a in ts.code_checks(outside)["alerts"]))

    # correct sheets pass
    w_open = warnings_for(GOOD_SHEET, "01-opening-two-attendants.json")
    check("valid opening fixture: no warnings", w_open == [], str(w_open))
    w_morn = warnings_for(GOOD_MORNING, "02-morning-one-attendant-orientations.json")
    check("valid fixture for the failed request: no warnings", w_morn == [], str(w_morn))
    _, computed = sc.validate_schedule(GOOD_SHEET, ts.code_checks(ts.normalize_request(load_sample("01-opening-two-attendants.json"))[0]))
    check("workload computed from the schedule: 80 and 95 minutes, 46% and 54%",
          computed["Attendant 1"] == {"minutes": 80, "percent_of_shift": 33, "share_of_total": 46}
          and computed["Attendant 2"] == {"minutes": 95, "percent_of_shift": 40, "share_of_total": 54}, str(computed))

    # one broken rule at a time (fixture mutations)
    sample2 = "02-morning-one-attendant-orientations.json"
    def mutated(old, new, sheet=GOOD_MORNING):
        assert sheet.count(old) == 1, old
        return sheet.replace(old, new)
    w = warnings_for(mutated("| 10:30 AM | 10:40 AM | Floor walk |", "| 10:15 AM | 10:25 AM | Floor walk |"), sample2)
    check("overlap: floor walk during an orientation is flagged", "[OVERLAP]" in tags(w), str(w))
    w = warnings_for(mutated("| 12:10 PM | 12:40 PM | Organize the dumbbell rack |",
                             "| 12:30 PM | 1:00 PM | Organize the dumbbell rack |"), sample2)
    check("overlap: task running into the Shift Handoff Note is flagged",
          any(x.startswith("[OVERLAP]") and "Handoff" in x for x in w), str(w))
    w = warnings_for(mutated("| 11:30 AM | 12:00 PM | Equipment orientation for a new member | P2 |\n", ""), sample2)
    check("dropped 11:30 AM orientation is flagged",
          any("11:30 AM is not scheduled" in x for x in w) and any("2 orientation(s) were requested but 1" in x for x in w), str(w))
    w = warnings_for(mutated("| 11:30 AM | 12:00 PM | Equipment orientation", "| 11:30 AM | 12:15 PM | Equipment orientation"), sample2)
    check("wrong orientation duration (45 minutes) is flagged",
          any(x.startswith("[DURATION]") and "45 minutes" in x for x in w), str(w))
    w = warnings_for(mutated("| 9:00 AM | 9:10 AM | Floor walk |", "| 9:00 AM | 9:20 AM | Floor walk |"), sample2)
    check("wrong floor walk duration (20 minutes) is flagged", any(x.startswith("[DURATION]") and "Floor walk" in x for x in w), str(w))
    w = warnings_for(mutated("| 12:00 PM | 12:10 PM | Floor walk | P3 |\n", ""), sample2)
    check("missing 12:00 to 1:00 PM floor walk is flagged",
          any("No floor walk starts between 12:00 PM and 1:00 PM" in x for x in w), str(w))
    w = warnings_for(mutated("200 minutes scheduled, 83% of shift time", "135 minutes scheduled, 56% of shift time"), sample2)
    check("wrong workload minutes and percentage are flagged with the correct numbers",
          any(x.startswith("[WORKLOAD MATH]") and "200 minutes, 83%" in x for x in w), str(w))
    w = warnings_for(mutated("46% of all scheduled task time", "60% of all scheduled task time", GOOD_SHEET),
                     "01-opening-two-attendants.json")
    check("wrong share of all task time is flagged", "[WORKLOAD MATH]" in tags(w), str(w))
    heavy = mutated("| 8:10 AM | 8:25 AM | Organizing round | P3 |",
                    "| 8:10 AM | 8:25 AM | Organizing round | P3 |\n| 8:25 AM | 8:55 AM | Detailed zone clean: Zone B | P3 |", GOOD_SHEET)
    heavy = heavy.replace("| 6:30 AM | 6:40 AM | Floor walk | P3 |", "| 6:30 AM | 6:40 AM | Floor walk | P3 |\n| 6:40 AM | 6:55 AM | Organizing round | P3 |")
    _, heavy_comp = sc.validate_schedule(heavy, ts.code_checks(ts.normalize_request(load_sample("01-opening-two-attendants.json"))[0]))
    w = warnings_for(heavy, "01-opening-two-attendants.json")
    check("more than 60% of task time for one attendant is flagged",
          heavy_comp["Attendant 2"]["share_of_total"] > 60 and any(x.startswith("[WORKLOAD]") and "60%" in x for x in w),
          str(heavy_comp))
    w = warnings_for(GOOD_MORNING.replace("| Start | End | Task | Level |\n|---|---|---|---|",
                                          "| Time | Task | Level |\n|---|---|---|").replace(" | 9:10 AM | Floor walk", "–9:10 AM | Floor walk"),
                     sample2)
    check("single Time column instead of Start and End is flagged", any("separate Start and End columns" in x for x in w), str(w[:2]))
    w = warnings_for(mutated("None\n\n## Ranked", "- WORKLOAD: one attendant cannot fit two orientations.\n\n## Ranked"), sample2)
    check("untagged and unsupported WORKLOAD alert is flagged", {"[ALERT FORMAT]", "[ALERT CHECK]"} <= tags(w), str(w))
    w = warnings_for(mutated("| 9:25 AM | 9:35 AM | Restocking check | P3 |", "| 9:25 AM | 9:55 AM | Break | Break |"), sample2)
    check("break on a 4-hour shift is flagged", any(x.startswith("[BREAK]") and "no break is required" in x for x in w), str(w))
    r4, _ = ts.normalize_request(load_sample("04-custom-long-shift-one-attendant.json"))
    w, _ = sc.validate_schedule(GOOD_MORNING, ts.code_checks(r4))
    check("missing required break on an 8-hour shift is flagged", any("needs exactly one 30-minute break" in x for x in w))
    tilde = mutated("- two orientations (60 minutes)", "- ~60 minutes of orientations, ~140 minutes routine")
    check("tilde is removed so Markdown cannot strike text through",
          "~" not in ts.sanitize_markdown(tilde) and "about 60 minutes" in ts.sanitize_markdown(tilde))
    w = warnings_for(mutated("| 9:00 AM | 9:10 AM | Floor walk |", "| 8:50 AM | 9:10 AM | Floor walk |"), sample2)
    check("task starting before the shift is flagged", any("outside the shift" in x for x in w), str(w))

    # the 10 original logged runs (read only)
    raw = ts.LOG_FILE.read_bytes()
    check("original run log unchanged (sha256, 10 lines)",
          hashlib.sha256(raw).hexdigest() == ORIGINAL_LOG_SHA256 and len(raw.splitlines()) == 10)
    runs = logged_runs()
    failed = next(r for r in runs if r["timestamp"] == FAILED_RUN_TIMESTAMP)
    fr, _ = ts.normalize_request(failed["input"])
    fw = ts.check_output(ts.sanitize_markdown(failed["output"]), fr, ts.code_checks(fr))
    check("original failed run: old checks passed it, new checks flag it",
          {"[OVERLAP]", "[ORIENTATION]", "[ALERT CHECK]", "[ALERT FORMAT]", "[WORKLOAD MATH]", "[TIME FORMAT]"} <= tags(fw), str(tags(fw)))
    check("original failed run: both overlaps and the dropped 11:30 AM orientation are named",
          any("Equipment orientation" in x and "Floor walk" in x for x in fw if x.startswith("[OVERLAP]"))
          and any("Organize dumbbell rack" in x and "Shift Handoff Note" in x for x in fw if x.startswith("[OVERLAP]"))
          and any("11:30 AM is not scheduled" in x for x in fw))
    missing_walks = {}
    for rec in runs:
        rr, _ = ts.normalize_request(rec["input"])
        if ts.guardrail(rr):
            continue
        ww = ts.check_output(ts.sanitize_markdown(rec["output"]), rr, ts.code_checks(rr))
        if any(x.startswith("[FLOOR WALK]") for x in ww):
            missing_walks[rec["timestamp"]] = [x for x in ww if x.startswith("[FLOOR WALK]")]
    check("original runs with missing hourly floor walks are flagged (15:57:31, 16:02:44, 16:06:44)",
          {"2026-12-02T15:57:31+00:00", "2026-12-02T16:02:44+00:00", "2026-12-02T16:06:44+00:00"} <= set(missing_walks),
          str(sorted(missing_walks)))
    tilde_run = next(r for r in runs if r["timestamp"] == "2026-12-02T16:05:38+00:00")
    check("original run with '~' renders without it after sanitizing",
          "~" in tilde_run["output"] and "~" not in ts.sanitize_markdown(tilde_run["output"]))
    return failed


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
               and "chroma" not in p.parts and p.name not in {"proposal.md", "check_offline.py", "offline-checks.txt"}]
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

    failed = regression_checks()
    with tempfile.TemporaryDirectory() as tmp:
        log = Path(tmp) / "log.jsonl"
        collection = ts.get_collection(db_dir=Path(tmp) / "chroma")
        good = ts.generate_task_sheet(load_sample("02-morning-one-attendant-orientations.json"),
                                      client=FakeClient(GOOD_MORNING), log_path=log, collection=collection)
        replay = ts.generate_task_sheet(load_sample("02-morning-one-attendant-orientations.json"),
                                        client=FakeClient(failed["output"]), log_path=log, collection=collection)
        recs = [json.loads(x) for x in read_lines(log)]
        check("end to end: valid draft for the failed request has no warnings", good.status == "drafted" and good.warnings == [],
              str(good.warnings))
        check("end to end: replaying the failed output shows Automated Check Warnings to the supervisor",
              "## Automated Check Warnings" in replay.output and "[OVERLAP]" in replay.output
              and "11:30 AM is not scheduled" in replay.output)
        check("end to end: still one seven-field log line per request, in the temporary log",
              len(recs) == 2 and all(tuple(x) == ts.LOG_FIELDS for x in recs) and recs[1]["output"] == replay.output)

    real_log_after = real_log.read_bytes() if real_log.exists() else None
    check("capstone/runs/log.jsonl untouched by the offline checks", real_log_before == real_log_after)

    print(f"\nPassed: {sum(RESULTS)} of {len(RESULTS)}")
    return 0 if all(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
