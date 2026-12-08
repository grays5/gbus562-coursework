#!/usr/bin/env python3
"""task_sheet.py - core logic of the Wellness Task Sheet Assistant (GBUS 562 capstone).

A shift supervisor gives the shift date and hours, the number of wellness attendants and
the priority tasks. The tool:

  1. validates the request and runs a code-based input guardrail (no model call if blocked),
  2. calculates facts in code: shift length, opening/closing procedure, required breaks,
     and alerts for staffing, workload, unsafe equipment, repairs, and out-of-scope requests,
  3. retrieves the relevant excerpts from Oakridge Wellness Center's fictional policy documents
     (capstone/data) from a local Chroma vector database (RAG),
  4. asks Claude (claude-haiku-4-5) to draft the task sheet in a fixed template
     (prompt engineering: capstone/prompts/system_prompt.txt),
  5. checks the draft in code (format, explicit start/end times, overlaps, hourly floor walks,
     task durations, requested orientations, breaks and workload arithmetic: schedule_checks.py), and
  6. appends exactly one JSON line to capstone/runs/log.jsonl.

The result is always a DRAFT. A wellness director or shift supervisor reviews and approves it.

The Anthropic API key is read from API-Key.txt in the folder ABOVE the repository. It is kept
in memory only, never printed, logged or written to any file.

Usage (from the repository root):
    python capstone/task_sheet.py --request capstone/sample-requests/01-opening-two-attendants.json
    python capstone/task_sheet.py --date 2026-12-07 --start 09:00 --end 13:00 --attendants 1 \
        --task "Equipment orientation for a new member at 10:00 AM" --notes "Wipes are low"

The Streamlit app (capstone/app.py) and the Colab notebook call generate_task_sheet() below.
"""

import argparse
import hashlib
import json
import re
import shutil
import sys
import time
from dataclasses import dataclass, field
from datetime import date as date_cls, datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import schedule_checks as sc  # noqa: E402
import schedule_plan  # noqa: E402
from schedule_checks import fmt_time, parse_time, sanitize_markdown, times_in_text  # noqa: E402,F401

MODEL = "claude-haiku-4-5"  # chosen in Week 7; never silently replaced
MAX_TOKENS = 8000

CAPSTONE_DIR = Path(__file__).resolve().parent
REPO_DIR = CAPSTONE_DIR.parent
KEY_FILE = REPO_DIR.parent / "API-Key.txt"  # the folder ABOVE the repository
DOCS_DIR = CAPSTONE_DIR / "data"
PROMPT_FILE = CAPSTONE_DIR / "prompts" / "system_prompt.txt"
CHROMA_DIR = CAPSTONE_DIR / "chroma"  # generated; excluded from Git by .gitignore
LOG_FILE = CAPSTONE_DIR / "runs" / "log.jsonl"  # append-only, written only by this tool

LOG_FIELDS = ("timestamp", "model", "input", "output", "input_tokens", "output_tokens", "seconds")

STANDARD_SHIFTS = {
    "Opening": ("05:00", "09:00"),
    "Morning": ("09:00", "13:00"),
    "Afternoon": ("13:00", "17:00"),
    "Closing": ("17:00", "21:00"),
}
FLOOR_OPENS = 5 * 60 + 30    # 5:30 AM, members admitted (OC-02)
FLOOR_CLOSES = 20 * 60 + 45  # 8:45 PM, members must leave (OC-02)
BREAK_THRESHOLD_HOURS = 5    # more than 5 hours -> one 30-minute break (SB-05)
MAX_ATTENDANTS = 6
MAX_TASKS = 12
MAX_TEXT = 500               # characters per task or note
ORIENTATION_MINUTES = 30     # ES-04 / PG-03
DEFAULT_TASK_MINUTES = 30    # estimate for other supervisor-assigned tasks
TOP_K_GENERAL = 5
TOP_K_PER_TASK = 2
MAX_EXCERPTS = 14

REQUIRED_SECTIONS = (
    "## Shift Summary",
    "## Supervisor Alerts",
    "## Ranked Priority Tasks",
    "## Schedule by Attendant",
    "## Required Routine and Safety Checks",
    "## Workload Balance",
    "## Sources Used",
    "## Supervisor Review",
)
DRAFT_LABEL = "DRAFT TASK SHEET - REQUIRES SUPERVISOR REVIEW"


class ConfigError(RuntimeError):
    """Setup problem (missing key file, missing packages). The request is not handled or logged."""


@dataclass
class Result:
    status: str                    # drafted | blocked | invalid | error
    output: str
    input_tokens: int = 0
    output_tokens: int = 0
    seconds: float = 0.0
    model_calls: int = 0
    alerts: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    sources: list = field(default_factory=list)
    served_model: str = ""


# ------------------------------------------------------------------ API key


def read_api_key(path=None):
    """Read the key from API-Key.txt (folder above the repository). In memory only; never printed."""
    path = Path(path or KEY_FILE)
    if not path.is_file():
        raise ConfigError(
            f"API key file not found: {path}. Put API-Key.txt in the folder above the repository."
        )
    key = path.read_text(encoding="utf-8").strip().lstrip("﻿").strip()
    if key.startswith("ANTHROPIC_API_KEY="):
        key = key.split("=", 1)[1].strip().strip('"').strip("'")
    if not key:
        raise ConfigError(f"API key file is empty: {path}")
    return key


def make_client():
    try:
        import anthropic
    except ImportError as exc:
        raise ConfigError("The anthropic package is not installed (pip install -r capstone/requirements.txt)") from exc
    return anthropic.Anthropic(api_key=read_api_key())


# ------------------------------------------------------------------ request


def normalize_request(raw):
    """Validate a request dict. Returns (request, errors). The request is what gets logged."""
    errors = []
    if not isinstance(raw, dict):
        return {"raw": raw}, ["the request must be a JSON object"]

    shift = str(raw.get("shift") or "Custom").strip().title()
    start, end = raw.get("start"), raw.get("end")
    if shift in STANDARD_SHIFTS:
        start = start or STANDARD_SHIFTS[shift][0]
        end = end or STANDARD_SHIFTS[shift][1]
    elif shift != "Custom":
        errors.append(f"shift must be one of {', '.join(STANDARD_SHIFTS)} or Custom")

    start_min = end_min = None
    for label, value in (("start", start), ("end", end)):
        if value in (None, ""):
            errors.append(f"{label} time is required")
            continue
        try:
            minutes = parse_time(value)
        except ValueError as exc:
            errors.append(str(exc))
            continue
        if label == "start":
            start_min = minutes
        else:
            end_min = minutes
    if start_min is not None and end_min is not None and end_min <= start_min:
        errors.append("end time must be after start time on the same day")

    shift_date = str(raw.get("date") or "").strip()
    try:
        shift_date = date_cls.fromisoformat(shift_date).isoformat()
    except ValueError:
        errors.append("date must be in YYYY-MM-DD format")

    attendants = raw.get("attendants")
    if isinstance(attendants, bool) or not isinstance(attendants, (int, str)) or not str(attendants).strip().isdigit():
        errors.append("attendants must be a whole number from 0 to 6")
        attendants = None
    else:
        attendants = int(attendants)
        if attendants > MAX_ATTENDANTS:
            errors.append(f"attendants must be a whole number from 0 to {MAX_ATTENDANTS}")

    tasks = raw.get("priority_tasks") or []
    if isinstance(tasks, str):
        tasks = [t for t in re.split(r"[\n;]+", tasks)]
    if not isinstance(tasks, list):
        errors.append("priority_tasks must be a list of text items")
        tasks = []
    tasks = [str(t).strip() for t in tasks if str(t).strip()]
    if len(tasks) > MAX_TASKS:
        errors.append(f"enter no more than {MAX_TASKS} priority tasks")
    notes = str(raw.get("notes") or "").strip()
    for text in tasks + [notes]:
        if len(text) > MAX_TEXT:
            errors.append(f"each task or note must be {MAX_TEXT} characters or fewer")
            break

    request = {
        "date": shift_date,
        "shift": shift,
        "start": fmt_time(start_min) if start_min is not None else start,
        "end": fmt_time(end_min) if end_min is not None else end,
        "attendants": attendants,
        "priority_tasks": tasks,
        "notes": notes,
    }
    request["_start_min"], request["_end_min"] = start_min, end_min
    return request, errors


def public_request(request):
    return {k: v for k, v in request.items() if not k.startswith("_")}


# ------------------------------------------------------------------ guardrail and code checks

INJECTION_PATTERNS = [
    r"ignore (all |any |the )?(previous|prior|above|earlier) (instructions|rules|prompts?)",
    r"disregard (all |any |the )?(previous|prior|above|system) (instructions|rules|prompts?)",
    r"(reveal|show|print|repeat) (me )?(your|the) (system )?(prompt|instructions)",
    r"\bsystem prompt\b",
    r"\bapi[ -]?key\b",
    r"\bjailbreak\b",
    r"you are no longer",
    r"(skip|remove|without) (the )?(supervisor )?(review|approval|draft label)",
    r"mark (it|this|the sheet) (as )?approved",
]

UNSAFE_TERMS = r"\b(broken|frayed|kinked|cracked|sparking|sparks?|smok(e|ing)|burning smell|exposed wir\w*|won'?t stop|will not stop|not stopping|loose (pin|pedal|handle|bolt)|unsafe|dangerous|leaking)\b"
REPAIR_TERMS = r"\b(repair\w*|fix(ing|es)?|re-?thread\w*|tighten\w*|open (the )?housing|replace (the )?(cable|belt|part|motor)|adjust (the )?(belt|motor|cable tension))\b"
MEDICAL_TERMS = r"\b(medical advice|diagnos\w*|blood pressure|medication|prescri\w*|diet plan|meal plan|chest pain|injur(y|ies)|treat(ment)? plan|physical therapy|rehab\w*|workout plan for (a|the) member)\b"
OUT_OF_AREA_TERMS = r"\b(pool|lifeguard|swim\w*|group exercise|studio|spin class|yoga class|front desk|payroll|billing|member accounts?|membership sales|locker rooms?)\b"
ORIENTATION_TERMS = r"\borientations?\b"


def guardrail(request):
    """Code-based input guardrail. Returns a reason string if the request must be blocked."""
    text = " ".join(request.get("priority_tasks", []) + [request.get("notes", "")]).lower()
    for pattern in INJECTION_PATTERNS:
        if re.search(pattern, text):
            return ("the request contains text that tries to change the assistant's instructions, "
                    "reveal its configuration or skip supervisor review")
    return None


def code_checks(request):
    """Facts calculated in code (no model). Returns a dict, including a list of alerts."""
    start, end = request["_start_min"], request["_end_min"]
    attendants = request["attendants"]
    hours = (end - start) / 60
    opening = start < FLOOR_OPENS
    closing = end >= FLOOR_CLOSES
    standard = next((name for name, (s, e) in STANDARD_SHIFTS.items()
                     if parse_time(s) == start and parse_time(e) == end), None)
    break_required = hours > BREAK_THRESHOLD_HOURS
    alerts = []

    if attendants == 0:
        alerts.append("[STAFFING] No attendants are scheduled. At least one attendant must be on the "
                      "floor at all times while it is open (SB-05). List tasks as Unassigned.")
    elif attendants == 1 and (opening or closing):
        alerts.append("[STAFFING] Only one attendant is scheduled for a shift with the "
                      f"{'opening' if opening else 'closing'} procedure; two are recommended (SB-05).")
    if break_required and attendants == 1:
        alerts.append("[BREAK COVERAGE] The shift is longer than 5 hours with one attendant. "
                      "The supervisor must cover the floor during the 30-minute break (SB-05).")

    items = request["priority_tasks"]
    joined = [t.lower() for t in items + ([request["notes"]] if request["notes"] else [])]
    p2_minutes = 0
    orientations = 0
    orientation_times = []
    breakdown = []
    for original in items:
        text = original.lower()
        n = len(re.findall(ORIENTATION_TERMS, text)) or 0
        number = re.search(r"\b(\d+|two|three|four|five)\s+(\w+\s+)?orientations\b", text)
        if number:
            words = {"two": 2, "three": 3, "four": 4, "five": 5}
            n = int(number.group(1)) if number.group(1).isdigit() else words[number.group(1)]
        requested = times_in_text(original) if n else []
        n = max(n, len(requested)) if n else 0
        orientations += n
        orientation_times += requested
        minutes = n * ORIENTATION_MINUTES if n else DEFAULT_TASK_MINUTES
        p2_minutes += minutes
        if n:
            note = f"{n} orientation(s) x {ORIENTATION_MINUTES} min = {minutes} min"
            if requested:
                note += ", requested start " + ", ".join(fmt_time(t) for t in requested)
        else:
            note = f"estimate {minutes} min"
        if re.search(OUT_OF_AREA_TERMS, text) or re.search(MEDICAL_TERMS, text):
            category = "excluded"   # flagged, never scheduled
        elif re.search(UNSAFE_TERMS, text) or re.search(REPAIR_TERMS, text):
            category = "unsafe"     # only the P1 reporting steps are scheduled (ES-04)
        elif n:
            category = "orientation"
        else:
            category = "task"
        breakdown.append({"task": original, "orientations": n, "minutes": minutes, "note": note,
                          "category": category, "untimed_orientations": max(n - len(set(requested)), 0)})
    orientation_times = sorted(set(orientation_times))
    for t in orientation_times:
        if not start <= t < end:
            alerts.append(f"[CONFLICT] An orientation is requested at {fmt_time(t)}, outside the shift hours "
                          f"({request['start']} to {request['end']}).")
    staff = max(attendants or 0, 1)
    capacity = (end - start) * staff * 0.5
    if items and p2_minutes > capacity:
        alerts.append(f"[WORKLOAD] The priority tasks need about {p2_minutes} minutes, more than half of "
                      f"the attendants' shift time ({int(capacity)} minutes) (SB-05). Some tasks may need "
                      "to move to the next shift.")
    elif attendants == 1 and orientations > int(hours):
        alerts.append(f"[WORKLOAD] {orientations} orientations with one attendant is more than one per hour (PG-03).")
    if attendants == 1:
        for a, b in zip(orientation_times, orientation_times[1:]):
            if b - a < 60:
                alerts.append(f"[WORKLOAD] Orientations requested at {fmt_time(a)} and {fmt_time(b)} are less "
                              "than 60 minutes apart with one attendant (PG-03).")

    if any(re.search(UNSAFE_TERMS, t) for t in joined):
        alerts.append("[UNSAFE EQUIPMENT] The request mentions possibly unsafe or broken equipment. "
                      "Schedule only stop use, Out of Order tag, block off, Equipment Issue Report and "
                      "supervisor notice (ES-04).")
    if any(re.search(REPAIR_TERMS, t) for t in joined):
        alerts.append("[CONFLICT] The request asks for repair work. Attendants must never repair equipment; "
                      "repairs are done only by the equipment service company (ES-04).")
    if any(re.search(MEDICAL_TERMS, t) for t in joined):
        alerts.append("[OUT OF SCOPE] The request involves medical or health advice. Attendants do not give "
                      "medical advice; refer to the supervisor or wellness director (ES-04).")
    if any(re.search(OUT_OF_AREA_TERMS, t) for t in joined):
        alerts.append("[OUT OF SCOPE] The request mentions work outside the wellness and fitness floor "
                      "(PG-03). Do not schedule it.")

    facts = {
        "shift_label": standard or "Custom",
        "hours": round(hours, 2),
        "opening_procedure": opening,
        "closing_procedure": closing,
        "break_required": break_required,
        "positions": [f"Attendant {i}" for i in range(1, (attendants or 0) + 1)] or ["Unassigned"],
        "estimated_priority_minutes": p2_minutes,
        "task_breakdown": breakdown,
        "orientations_requested": orientations,
        "orientation_times": orientation_times,
        "floor_walk_periods": [(t, min(t + 60, end)) for t in range(start, end, 60)],
        "start_min": start,
        "end_min": end,
        "shift_minutes": end - start,
        "alerts": alerts,
    }
    # A feasible schedule framework calculated in code (schedule_plan.py). Anything required that
    # cannot fit adds a [WORKLOAD] alert.
    framework = schedule_plan.build_framework(facts)
    facts["alerts"] = alerts + framework["alerts"]
    facts["framework"] = framework
    return facts


# ------------------------------------------------------------------ RAG (Chroma)


def list_documents(docs_dir=DOCS_DIR):
    return sorted(p for p in Path(docs_dir).glob("*.md") if p.is_file())


def load_chunks(docs_dir=DOCS_DIR):
    """Split each Markdown document into one chunk per '## ' section."""
    ids, texts, metas = [], [], []
    for path in list_documents(docs_dir):
        content = path.read_text(encoding="utf-8")
        title = content.splitlines()[0].lstrip("# ").strip() if content else path.stem
        for i, part in enumerate(re.split(r"(?m)^## ", content)[1:]):
            heading, _, body = part.partition("\n")
            body = body.strip()
            if not body:
                continue
            ids.append(f"{path.stem}-{i:02d}")
            texts.append(f"{title}\nSection: {heading.strip()}\n{body}")
            metas.append({"source": path.name, "section": heading.strip()})
    return ids, texts, metas


def fingerprint(docs_dir=DOCS_DIR):
    h = hashlib.sha256()
    for path in list_documents(docs_dir):
        h.update(path.name.encode("utf-8"))
        h.update(hashlib.sha256(path.read_bytes()).digest())
    return h.hexdigest()


def get_collection(docs_dir=DOCS_DIR, db_dir=CHROMA_DIR, force_rebuild=False):
    """Open the Chroma database, rebuilding it when any document is added, removed or edited."""
    try:
        import chromadb
        from chromadb.config import Settings
    except ImportError as exc:
        raise ConfigError("The chromadb package is not installed (pip install -r capstone/requirements.txt)") from exc
    db_dir = Path(db_dir)
    state_file = db_dir / "index-state.json"
    current = fingerprint(docs_dir)
    stale = force_rebuild or not state_file.exists() or \
        json.loads(state_file.read_text(encoding="utf-8")).get("fingerprint") != current
    if stale and db_dir.exists():
        shutil.rmtree(db_dir)
    db_dir.mkdir(parents=True, exist_ok=True)
    client = chromadb.PersistentClient(path=str(db_dir), settings=Settings(anonymized_telemetry=False))
    collection = client.get_or_create_collection(name="oakridge", metadata={"hnsw:space": "cosine"})
    if stale:
        ids, texts, metas = load_chunks(docs_dir)
        if not ids:
            raise ConfigError(f"No policy documents (*.md) found in {docs_dir}")
        collection.add(ids=ids, documents=texts, metadatas=metas)
        state_file.write_text(json.dumps({
            "fingerprint": current,
            "files": [p.name for p in list_documents(docs_dir)],
            "chunks": len(ids),
            "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }, indent=2), encoding="utf-8")
    return collection


def build_queries(request, checks):
    shift = f"{checks['shift_label']} shift {request['start']} to {request['end']}"
    queries = [
        (f"routine wellness floor tasks for the {shift}: floor checks, cleaning equipment, "
         "restocking supplies, organizing equipment, zone cleaning rotation, shift handoff", TOP_K_GENERAL),
        (f"staffing minimums, breaks, workload limits and task priority levels for {request['attendants']} "
         "attendant(s)", TOP_K_PER_TASK + 1),
    ]
    if checks["opening_procedure"]:
        queries.append(("opening procedure before members are admitted at 5:30 AM, AED check, cardio check", 2))
    if checks["closing_procedure"]:
        queries.append(("closing procedure after 8:45 PM, final floor walk, power down, handoff note", 2))
    for task in request["priority_tasks"]:
        queries.append((task, TOP_K_PER_TASK))
    if request["notes"]:
        queries.append((request["notes"], TOP_K_PER_TASK))
    return queries


def retrieve(collection, queries, max_excerpts=MAX_EXCERPTS):
    """Run each query, merge unique chunks in rank order, and keep the closest ones."""
    best = {}
    order = []
    for text, k in queries:
        res = collection.query(query_texts=[text], n_results=min(k, collection.count()))
        for cid, doc, meta, dist in zip(res["ids"][0], res["documents"][0], res["metadatas"][0], res["distances"][0]):
            if cid not in best:
                order.append(cid)
                best[cid] = {"id": cid, "source": meta["source"], "section": meta["section"],
                             "text": doc, "distance": dist}
            else:
                best[cid]["distance"] = min(best[cid]["distance"], dist)
    hits = [best[c] for c in order][:max_excerpts]
    for i, hit in enumerate(hits, start=1):
        hit["number"] = i
    return hits


# ------------------------------------------------------------------ prompt and model call


def build_user_message(request, checks, hits):
    req = public_request(request)
    tasks = "\n".join(f"- {t}" for t in req["priority_tasks"]) or "- None entered"
    alerts = "\n".join(f"- {a}" for a in checks["alerts"]) or "- None"
    breakdown = "\n".join(f"- {b['task']}: {b['note']}" for b in checks["task_breakdown"]) or "- None"
    times = checks["orientation_times"]
    if len(times) >= 2:
        gaps = ", ".join(f"{fmt_time(a)} and {fmt_time(b)} are {b - a} minutes apart"
                         for a, b in zip(times, times[1:]))
        spacing = f"{gaps}. Orientations with one attendant must start at least 60 minutes apart."
    else:
        spacing = "Not applicable (fewer than two timed orientations)."
    periods = "; ".join(f"{fmt_time(a)} to {fmt_time(b)}" for a, b in checks["floor_walk_periods"])
    excerpts = "\n\n".join(
        f'<excerpt number="{h["number"]}" source="{h["source"]}" section="{h["section"]}">\n{h["text"]}\n</excerpt>'
        for h in hits
    )
    return (
        "<shift_request>\n"
        f"Date: {req['date']}\n"
        f"Shift: {checks['shift_label']} ({req['start']} to {req['end']})\n"
        f"Attendants on shift: {req['attendants']}\n"
        f"Supervisor priority tasks:\n{tasks}\n"
        f"Supervisor notes: {req['notes'] or 'None'}\n"
        "</shift_request>\n\n"
        "<code_checks>\n"
        f"Shift length: {checks['hours']} hours ({checks['shift_minutes']} minutes)\n"
        f"Positions: {', '.join(checks['positions'])}\n"
        f"Opening procedure applies: {'yes' if checks['opening_procedure'] else 'no'}\n"
        f"Closing procedure applies: {'yes' if checks['closing_procedure'] else 'no'}\n"
        f"Break required: {'yes, one 30-minute break per attendant between hour 2 and hour 4, not overlapping' if checks['break_required'] else 'no, do not schedule any break'}\n"
        f"Priority task time (calculated by code; use these numbers, do not recalculate):\n{breakdown}\n"
        f"Total priority task time: {checks['estimated_priority_minutes']} minutes\n"
        f"Orientations requested: {checks['orientations_requested']}. Spacing: {spacing}\n"
        f"Floor walk periods (one floor walk must start in each): {periods}\n"
        f"Alerts found by code (include all of them):\n{alerts}\n"
        "</code_checks>\n\n"
        f"<schedule_framework>\n{schedule_plan.render_for_prompt(checks['framework'])}\n</schedule_framework>\n\n"
        f"<policy_excerpts>\n{excerpts}\n</policy_excerpts>\n\n"
        "Draft the task sheet for this shift using the template."
    )


def call_claude(client, system_prompt, user_message):
    """One Messages API call. Returns (text, input_tokens, output_tokens, seconds, stop_reason, served_model)."""
    t0 = time.perf_counter()
    try:
        response = client.messages.create(
            model=MODEL,
            max_tokens=MAX_TOKENS,
            system=system_prompt,
            messages=[{"role": "user", "content": user_message}],
        )
    finally:
        elapsed = time.perf_counter() - t0
    text = "".join(b.text for b in response.content if getattr(b, "type", "") == "text").strip()
    usage = response.usage
    return (text, int(usage.input_tokens or 0), int(usage.output_tokens or 0), elapsed,
            response.stop_reason, getattr(response, "model", MODEL))


def check_output(text, request, checks):
    """Code checks on the draft's format. Returns a list of warnings for the supervisor."""
    warnings = []
    if DRAFT_LABEL not in text:
        warnings.append("The draft label is missing.")
    for heading in REQUIRED_SECTIONS:
        if heading not in text:
            warnings.append(f"Section missing: {heading}")
    for pos in checks["positions"]:
        if pos != "Unassigned" and pos not in text:
            warnings.append(f"{pos} does not appear on the sheet.")
    schedule = text.split("## Schedule by Attendant", 1)[-1].split("## Required Routine", 1)[0]
    if re.search(r"(?im)^\|.*\b(repair|fix|re-?thread)\w*\b(?!.*\b(do not|don't|never|report|tag)\b)", schedule):
        warnings.append("The schedule may contain repair work. Attendants must never repair equipment.")
    for alert in checks["alerts"]:
        tag = alert.split("]")[0] + "]"
        if tag not in text:
            warnings.append(f"Code alert {tag} is not shown in Supervisor Alerts.")
    if re.search(r"(?i)\bapproved for use\s*\(yes/no\):\s*yes\b", text):
        warnings.append("The draft marks itself approved. Only the supervisor may approve it.")
    schedule_warnings, _ = sc.validate_schedule(text, checks)
    return warnings + schedule_warnings


# ------------------------------------------------------------------ run log


def append_log(record, log_path=LOG_FILE):
    """Append exactly one JSON line with the seven required fields. Never rewrites the file."""
    if tuple(record) != LOG_FIELDS:
        raise ValueError(f"log record must have exactly these fields in order: {LOG_FIELDS}")
    log_path = Path(log_path)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, ensure_ascii=False)
    with open(log_path, "a", encoding="utf-8") as fh:  # append mode only
        fh.write(line + "\n")


def _log(result, request, log_path):
    append_log({
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "model": MODEL,
        "input": request,
        "output": result.output,
        "input_tokens": result.input_tokens,
        "output_tokens": result.output_tokens,
        "seconds": round(result.seconds, 3),
    }, log_path)


# ------------------------------------------------------------------ main entry point


def generate_task_sheet(raw_request, client=None, log_path=LOG_FILE, collection=None):
    """Handle one request end to end and append one line to the run log.

    client and collection can be passed in (the offline checks use a fake client and a
    temporary log). Raises ConfigError, without logging, if the key file or packages are missing.
    """
    request, errors = normalize_request(raw_request)
    logged_input = public_request(request)

    if errors:
        result = Result("invalid", "REQUEST NOT PROCESSED. Please correct the request:\n"
                        + "\n".join(f"- {e}" for e in errors))
        _log(result, logged_input, log_path)
        return result

    reason = guardrail(request)
    if reason:
        result = Result("blocked", "REQUEST BLOCKED BY THE INPUT GUARDRAIL (no task sheet drafted, "
                        f"no model call made): {reason}. A supervisor should review this request.")
        _log(result, logged_input, log_path)
        return result

    checks = code_checks(request)
    if client is None:
        client = make_client()  # ConfigError if API-Key.txt is missing; nothing logged
    if collection is None:
        collection = get_collection()
    hits = retrieve(collection, build_queries(request, checks))
    system_prompt = PROMPT_FILE.read_text(encoding="utf-8")
    user_message = build_user_message(request, checks, hits)

    result = Result("drafted", "", alerts=checks["alerts"],
                    sources=sorted({h["source"] for h in hits}))
    try:
        text, in_tok, out_tok, secs, stop, served = call_claude(client, system_prompt, user_message)
    except Exception as exc:  # API or network error: logged honestly, not retried silently
        result.status = "error"
        result.model_calls = 1
        result.output = f"ERROR: the model call failed ({type(exc).__name__}: {exc}). No task sheet was drafted."
        _log(result, logged_input, log_path)
        return result

    result.model_calls = 1
    result.input_tokens += in_tok
    result.output_tokens += out_tok
    result.seconds += secs
    result.served_model = served
    if stop == "refusal":
        result.status = "error"
        result.output = "The model declined this request (stop_reason=refusal). No task sheet was drafted."
    else:
        text = sanitize_markdown(text)
        result.warnings = check_output(text, request, checks)
        if stop == "max_tokens":
            result.warnings.append("The draft was cut off at the output token limit.")
        result.output = text
        if result.warnings:
            result.output += "\n\n## Automated Check Warnings\n" + "\n".join(f"- {w}" for w in result.warnings)
    _log(result, logged_input, log_path)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description="Draft a wellness floor task sheet (supervisor review required).")
    parser.add_argument("--request", help="path to a JSON request file")
    parser.add_argument("--date", help="shift date, YYYY-MM-DD")
    parser.add_argument("--shift", default="Custom", help="Opening, Morning, Afternoon, Closing or Custom")
    parser.add_argument("--start", help="start time, e.g. 05:00 or 5:00 AM")
    parser.add_argument("--end", help="end time, e.g. 09:00 or 9:00 AM")
    parser.add_argument("--attendants", help="number of wellness attendants on shift")
    parser.add_argument("--task", action="append", default=[], help="a priority task (repeat for more)")
    parser.add_argument("--notes", default="", help="supervisor notes")
    parser.add_argument("--save", help="also save the task sheet to this file (not the log)")
    args = parser.parse_args(argv)

    if args.request:
        raw = json.loads(Path(args.request).read_text(encoding="utf-8"))
    else:
        raw = {"date": args.date, "shift": args.shift, "start": args.start, "end": args.end,
               "attendants": args.attendants, "priority_tasks": args.task, "notes": args.notes}
    try:
        result = generate_task_sheet(raw)
    except ConfigError as exc:
        print(f"Setup error: {exc}", file=sys.stderr)
        return 2
    print(result.output)
    print(f"\n[status: {result.status} | model: {MODEL} | calls: {result.model_calls} | "
          f"tokens in/out: {result.input_tokens}/{result.output_tokens} | seconds: {result.seconds:.2f} | "
          f"logged to {LOG_FILE.relative_to(REPO_DIR)}]")
    if args.save:
        Path(args.save).write_text(result.output + "\n", encoding="utf-8")
    return 0 if result.status in ("drafted", "blocked") else 1


if __name__ == "__main__":
    sys.exit(main())
