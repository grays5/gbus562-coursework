"""schedule_checks.py - deterministic checks of a drafted task sheet (no model calls).

The model writes the sheet in Markdown. This module parses its tables and checks, in code:

  [TIME FORMAT]  every scheduled task has an explicit start and end time inside the shift
  [OVERLAP]      no attendant has two tasks at the same time
  [FLOOR WALK]   a floor walk starts in every 60-minute period of the shift (RT-01)
  [DURATION]     standard task times: orientation 30, floor walk 10, zone clean 30, break 30,
                 Shift Handoff Note up to 15 minutes ending at the shift end (RT-01, ES-04, SB-05);
                 a wipe-down of high-touch surfaces, restocking check or organizing round no longer
                 than its RT-01 time (15, 10 and 15 minutes; PG-03 allows them to be shortened)
  [ORIENTATION]  every requested orientation is scheduled at its requested time, and with one
                 attendant orientations start at least 60 minutes apart (PG-03)
  [BREAK]        breaks appear only when required, last 30 minutes, fall between hour 2 and 4,
                 and do not overlap between attendants (SB-05)
  [WORKLOAD MATH] the Workload Balance minutes and percentages match the schedule
  [WORKLOAD]     no attendant has more than 60% of all scheduled task time (PG-03)
  [ALERT FORMAT] every Supervisor Alerts line is "None" or "- [TYPE] ..."
  [ALERT CHECK]  a WORKLOAD alert the code's calculation does not support

Each problem becomes one warning string that starts with its tag. The warnings are shown to the
supervisor under "Automated Check Warnings"; nothing is fixed silently except the "~" character.
"""

import re

ALERT_TYPES = ("STAFFING", "WORKLOAD", "UNSAFE EQUIPMENT", "CONFLICT", "OUT OF SCOPE", "BREAK COVERAGE")
FLOOR_WALK_MINUTES = 10
ORIENTATION_MINUTES = 30
ZONE_CLEAN_MINUTES = 30
BREAK_MINUTES = 30
HANDOFF_MAX_MINUTES = 15
ROUTINE_MAX_MINUTES = {"wipe-down": 15, "restocking check": 10, "organizing round": 15}  # RT-01 standard times
MAX_SHARE_PERCENT = 60
MINUTE_TOLERANCE = 5
PERCENT_TOLERANCE = 2

TIME_RE = re.compile(r"\b(\d{1,2})(?::(\d{2}))?\s*([AaPp])\.?\s*[Mm]\.?")


# ------------------------------------------------------------------ times


def parse_time(value):
    """Accept '05:00', '5:00', '17:30', '5:00 AM', '5 PM'. Returns minutes after midnight."""
    text = str(value).strip().upper().replace(".", "")
    m = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?\s*(AM|PM)?", text)
    if not m:
        raise ValueError(f"time '{value}' is not in a format like 05:00 or 5:00 AM")
    hour, minute, ampm = int(m.group(1)), int(m.group(2) or 0), m.group(3)
    if ampm:
        if not 1 <= hour <= 12:
            raise ValueError(f"time '{value}' has an hour outside 1-12")
        hour = hour % 12 + (12 if ampm == "PM" else 0)
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"time '{value}' is not a valid time")
    return hour * 60 + minute


def fmt_time(minutes):
    hour, minute = divmod(minutes, 60)
    suffix = "AM" if hour < 12 else "PM"
    return f"{(hour % 12) or 12}:{minute:02d} {suffix}"


def times_in_text(text):
    """All clock times written with AM/PM in a piece of text, in minutes."""
    found = []
    for m in TIME_RE.finditer(text or ""):
        try:
            found.append(parse_time(f"{m.group(1)}:{m.group(2) or '00'} {m.group(3)}M"))
        except ValueError:
            pass
    return found


def _clean(cell):
    return re.sub(r"[*`_]", "", cell or "").strip()


def parse_clock_cell(cell):
    """A cell holding exactly one time such as '10:00 AM'. Returns minutes or None."""
    text = _clean(cell)
    if not re.fullmatch(r"\d{1,2}(:\d{2})?\s*[AaPp]\.?\s*[Mm]\.?", text):
        return None
    try:
        return parse_time(text)
    except ValueError:
        return None


def parse_legacy_range(cell):
    """Old single 'Time' column: '10:00 AM' or '5:05–5:15 AM'. Returns (start, end-or-None)."""
    text = _clean(cell)
    parts = re.split(r"\s*(?:–|—|-|\bto\b)\s*", text)
    if len(parts) == 1:
        return parse_clock_cell(parts[0]), None
    if len(parts) != 2:
        return None, None
    first, second = parts
    end = parse_clock_cell(second)
    if end is None:
        return None, None
    start = parse_clock_cell(first)
    if start is None:  # '5:05–5:15 AM': borrow the suffix from the end time
        suffix = re.search(r"[AaPp]\.?\s*[Mm]", second)
        start = parse_clock_cell(f"{first} {suffix.group(0)}") if suffix else None
        if start is not None and start > end:
            other = "PM" if suffix.group(0).upper().startswith("A") else "AM"
            start = parse_clock_cell(f"{first} {other}")
    return start, end


# ------------------------------------------------------------------ Markdown parsing


def sanitize_markdown(text):
    """Remove '~', which Markdown renderers (GitHub, Colab, Streamlit) can turn into strikethrough."""
    text = re.sub(r"~+\s*(?=\d)", "about ", text)
    return text.replace("~", "")


def split_sections(text):
    """Map each '## ' heading to the text under it."""
    sections, current = {}, None
    for line in text.splitlines():
        m = re.match(r"^##\s+(?!#)(.*)$", line)
        if m:
            current = m.group(1).strip()
            sections[current] = []
        elif current is not None:
            sections[current].append(line)
    return {k: "\n".join(v) for k, v in sections.items()}


def parse_table(block):
    """Rows of the first Markdown table in block, as dicts keyed by lower-case header."""
    lines = [ln.strip() for ln in block.splitlines() if ln.strip().startswith("|")]
    if not lines:
        return [], []
    header = [_clean(c).lower() for c in lines[0].strip("|").split("|")]
    rows = []
    for ln in lines[1:]:
        cells = [c.strip() for c in ln.strip("|").split("|")]
        if all(re.fullmatch(r":?-{2,}:?", c.replace(" ", "")) for c in cells if c):
            continue
        rows.append(dict(zip(header, cells)))
    return header, rows


def parse_schedule(text):
    """Returns {'Attendant 1': {'header': [...], 'rows': [row, ...]}, ...} from Schedule by Attendant.

    Each row: {'start', 'end' (minutes or None), 'task', 'level', 'legacy' (bool)}.
    """
    section = split_sections(text).get("Schedule by Attendant", "")
    schedule = {}
    for part in re.split(r"(?m)^###\s+", section)[1:]:
        heading, _, body = part.partition("\n")
        name = _clean(heading)
        header, raw_rows = parse_table(body)
        rows = []
        legacy = "start" not in header or "end" not in header
        for r in raw_rows:
            if not legacy:
                start, end = parse_clock_cell(r.get("start")), parse_clock_cell(r.get("end"))
            else:
                start, end = parse_legacy_range(r.get("time", ""))
            rows.append({"start": start, "end": end, "task": _clean(r.get("task", "")),
                         "level": _clean(r.get("level", "")), "legacy": legacy,
                         "raw": " | ".join(r.values())})
        schedule[name] = {"header": header, "rows": rows}
    return schedule


def is_break(row):
    return row["level"].lower() == "break" or re.match(r"(?i)^(meal\s+)?break\b(?!fast)", row["task"]) is not None


def kind_of(row):
    task = row["task"].lower()
    if is_break(row):
        return "break"
    if "orientation" in task:
        return "orientation"
    if "floor walk" in task:
        return "floor walk"
    if "handoff note" in task:
        return "handoff"
    if "zone" in task and "clean" in task:
        return "zone clean"
    return "other"


def routine_kind(task):
    """RT-01 routine tasks with a standard time that may be shortened but not stretched."""
    task = task.lower()
    if "high-touch" in task or re.search(r"\bwipe-down of\b", task):
        return "wipe-down"
    if re.search(r"\brestock\w*\s+check", task):
        return "restocking check"
    if "organizing round" in task:
        return "organizing round"
    return None


def _span(row):
    return f"{fmt_time(row['start'])} to {fmt_time(row['end'])}" if row["end"] is not None else fmt_time(row["start"])


# ------------------------------------------------------------------ checks


def compute_workload(schedule, shift_minutes):
    """Scheduled task minutes per attendant (rows with start and end, breaks excluded)."""
    minutes = {}
    for name, table in schedule.items():
        minutes[name] = sum(r["end"] - r["start"] for r in table["rows"]
                            if r["start"] is not None and r["end"] is not None
                            and r["end"] > r["start"] and not is_break(r))
    total = sum(minutes.values())
    return {name: {"minutes": m,
                   "percent_of_shift": round(100 * m / shift_minutes) if shift_minutes else 0,
                   "share_of_total": round(100 * m / total) if total else 0}
            for name, m in minutes.items()}


WORKLOAD_LINE = re.compile(
    r"Attendant\s+(\d+)\s*:\s*(\d+)\s+minutes\s+scheduled\s*,\s*(\d+(?:\.\d+)?)\s*%\s+of\s+shift\s+time\s*,"
    r"\s*(\d+(?:\.\d+)?)\s*%\s+of\s+all\s+scheduled\s+task\s+time", re.IGNORECASE)


def validate_schedule(text, facts):
    """Deterministic schedule checks. facts comes from task_sheet.code_checks().

    Returns (warnings, computed_workload).
    """
    warnings = []
    start, end = facts["start_min"], facts["end_min"]
    shift_minutes = end - start
    positions = [p for p in facts["positions"] if p != "Unassigned"]
    sections = split_sections(text)

    # Supervisor Alerts format, and WORKLOAD alerts the code did not raise
    alerts_text = sections.get("Supervisor Alerts", "")
    for line in (ln.strip() for ln in alerts_text.splitlines()):
        if not line or re.fullmatch(r"-?\s*None\.?", line, re.IGNORECASE):
            continue
        if not re.match(r"^- \[(%s)\] \S" % "|".join(ALERT_TYPES), line):
            warnings.append(f"[ALERT FORMAT] Supervisor Alerts line is not in the form '- [TYPE] ...': {line[:80]}")
    code_workload = any(a.startswith("[WORKLOAD]") for a in facts["alerts"])
    if re.search(r"\bWORKLOAD\b", alerts_text) and not code_workload:
        warnings.append("[ALERT CHECK] The draft adds a WORKLOAD alert, but the code's workload calculation "
                        f"found none ({facts['estimated_priority_minutes']} priority minutes). Verify it before approving.")

    # Ranked Priority Tasks: explicit start and end times
    _, ranked = parse_table(sections.get("Ranked Priority Tasks", ""))
    for r in ranked:
        rs, re_ = parse_clock_cell(r.get("start")), parse_clock_cell(r.get("end"))
        label = _clean(r.get("task", ""))[:60]
        if rs is None or re_ is None:
            warnings.append(f"[TIME FORMAT] Ranked Priority Tasks row '{label}' needs a Start and an End time "
                            "such as 10:00 AM.")
        elif not (start <= rs < re_ <= end):
            warnings.append(f"[TIME FORMAT] Ranked Priority Tasks row '{label}' ({fmt_time(rs)} to "
                            f"{fmt_time(re_)}) is not inside the shift.")

    if not positions:
        return warnings, {}

    schedule = parse_schedule(text)
    for pos in positions:
        if pos not in schedule:
            warnings.append(f"[TIME FORMAT] {pos} has no schedule table under Schedule by Attendant.")
    schedule = {k: v for k, v in schedule.items() if k in positions}

    # Explicit start and end times inside the shift
    for name, table in schedule.items():
        if any(r["legacy"] for r in table["rows"]) or not table["rows"]:
            warnings.append(f"[TIME FORMAT] {name}'s schedule must have separate Start and End columns.")
        for r in table["rows"]:
            if r["start"] is None or r["end"] is None:
                warnings.append(f"[TIME FORMAT] {name}: '{r['task'][:60]}' needs an explicit start and end time.")
            elif r["end"] <= r["start"]:
                warnings.append(f"[TIME FORMAT] {name}: '{r['task'][:60]}' ends before it starts ({_span(r)}).")
            elif not (start <= r["start"] and r["end"] <= end):
                warnings.append(f"[TIME FORMAT] {name}: '{r['task'][:60]}' ({_span(r)}) is outside the shift.")

    # Overlapping assignments for the same attendant
    for name, table in schedule.items():
        rows = [r for r in table["rows"] if r["start"] is not None]
        for i in range(len(rows)):
            for j in range(i + 1, len(rows)):
                a, b = rows[i], rows[j]
                if a["end"] is not None and b["end"] is not None:
                    clash = a["start"] < b["end"] and b["start"] < a["end"]
                elif a["end"] is not None:  # b has only a start time
                    clash = a["start"] <= b["start"] < a["end"]
                elif b["end"] is not None:
                    clash = b["start"] <= a["start"] < b["end"]
                else:
                    clash = a["start"] == b["start"]
                if clash:
                    warnings.append(f"[OVERLAP] {name}: '{a['task'][:50]}' ({_span(a)}) overlaps "
                                    f"'{b['task'][:50]}' ({_span(b)}).")

    all_rows = [(name, r) for name, t in schedule.items() for r in t["rows"] if r["start"] is not None]

    # Hourly floor walks (any attendant)
    walk_starts = [r["start"] for _, r in all_rows if kind_of(r) == "floor walk"]
    for p_start, p_end in facts["floor_walk_periods"]:
        if not any(p_start <= s < p_end for s in walk_starts):
            warnings.append(f"[FLOOR WALK] No floor walk starts between {fmt_time(p_start)} and {fmt_time(p_end)} (RT-01).")

    # Standard task durations
    for name, r in all_rows:
        if r["end"] is None or r["end"] <= r["start"]:
            continue
        minutes, kind = r["end"] - r["start"], kind_of(r)
        expected = {"orientation": ORIENTATION_MINUTES, "floor walk": FLOOR_WALK_MINUTES,
                    "zone clean": ZONE_CLEAN_MINUTES, "break": BREAK_MINUTES}.get(kind)
        if expected and minutes != expected:
            warnings.append(f"[DURATION] {name}: '{r['task'][:50]}' is {minutes} minutes; the policy time is "
                            f"{expected} minutes.")
        routine = routine_kind(r["task"]) if kind == "other" else None
        if routine and minutes > ROUTINE_MAX_MINUTES[routine]:
            warnings.append(f"[DURATION] {name}: '{r['task'][:50]}' is {minutes} minutes; the RT-01 time for a "
                            f"{routine} is {ROUTINE_MAX_MINUTES[routine]} minutes.")
        if kind == "handoff" and (minutes > HANDOFF_MAX_MINUTES or r["end"] != end):
            warnings.append(f"[DURATION] {name}: the Shift Handoff Note ({_span(r)}) must take up to "
                            f"{HANDOFF_MAX_MINUTES} minutes and end at {fmt_time(end)}.")

    # Requested orientations
    orient = sorted({r["start"] for _, r in all_rows if kind_of(r) == "orientation"})
    if not code_workload:  # without a code WORKLOAD alert, every requested orientation must be kept
        # an orientation requested outside the shift already has a [CONFLICT] alert and cannot be scheduled
        outside = sum(1 for t in facts["orientation_times"] if not start <= t < end)
        if len(orient) < facts["orientations_requested"] - outside:
            warnings.append(f"[ORIENTATION] {facts['orientations_requested'] - outside} orientation(s) were requested but "
                            f"{len(orient)} are scheduled, and the code found no workload reason to drop any.")
        for t in facts["orientation_times"]:
            if start <= t < end and t not in orient:
                warnings.append(f"[ORIENTATION] The orientation requested at {fmt_time(t)} is not scheduled at "
                                "that time.")
    if len(positions) == 1:
        for a, b in zip(orient, orient[1:]):
            if b - a < 60:
                warnings.append(f"[ORIENTATION] Orientations at {fmt_time(a)} and {fmt_time(b)} are less than "
                                "60 minutes apart with one attendant (PG-03).")

    # Breaks
    breaks = {name: [r for r in t["rows"] if is_break(r) and r["start"] is not None] for name, t in schedule.items()}
    if not facts["break_required"]:
        for name, rows in breaks.items():
            if rows:
                warnings.append(f"[BREAK] {name} has a break, but no break is required for a shift of "
                                f"{facts['hours']} hours (SB-05).")
    else:
        spans = []
        for name in schedule:
            rows = breaks.get(name, [])
            if len(rows) != 1:
                warnings.append(f"[BREAK] {name} needs exactly one 30-minute break; found {len(rows)} (SB-05).")
                continue
            b = rows[0]
            if b["end"] is not None and not (start + 120 <= b["start"] and b["end"] <= start + 240):
                warnings.append(f"[BREAK] {name}'s break ({_span(b)}) is not between hour 2 and hour 4 of the "
                                "shift (SB-05).")
            spans.append((name, b))
        for i in range(len(spans)):
            for j in range(i + 1, len(spans)):
                (n1, b1), (n2, b2) = spans[i], spans[j]
                if b1["end"] and b2["end"] and b1["start"] < b2["end"] and b2["start"] < b1["end"]:
                    warnings.append(f"[BREAK] {n1} and {n2} have overlapping breaks, leaving the floor unattended.")

    # Workload numbers
    computed = compute_workload(schedule, shift_minutes)
    workload_text = sections.get("Workload Balance", "")
    stated = {f"Attendant {m.group(1)}": m for m in WORKLOAD_LINE.finditer(workload_text)}
    for name, c in computed.items():
        m = stated.get(name)
        if not m:
            warnings.append(f"[WORKLOAD MATH] The Workload Balance line for {name} is missing or not in the form "
                            f"'{name}: N minutes scheduled, N% of shift time, N% of all scheduled task time'. "
                            f"Computed from the schedule: {c['minutes']} minutes, {c['percent_of_shift']}% of shift "
                            f"time, {c['share_of_total']}% of all scheduled task time.")
            continue
        s_min, s_pct, s_share = int(m.group(2)), float(m.group(3)), float(m.group(4))
        if (abs(s_min - c["minutes"]) > MINUTE_TOLERANCE or abs(s_pct - c["percent_of_shift"]) > PERCENT_TOLERANCE
                or abs(s_share - c["share_of_total"]) > PERCENT_TOLERANCE):
            warnings.append(f"[WORKLOAD MATH] {name}: the sheet says {s_min} minutes, {s_pct:g}% of shift time, "
                            f"{s_share:g}% of all task time; the schedule adds up to {c['minutes']} minutes, "
                            f"{c['percent_of_shift']}% and {c['share_of_total']}%.")
    if len(computed) >= 2:
        for name, c in computed.items():
            if c["share_of_total"] > MAX_SHARE_PERCENT:
                warnings.append(f"[WORKLOAD] {name} has {c['share_of_total']}% of all scheduled task time; the "
                                f"PG-03 limit is {MAX_SHARE_PERCENT}%.")
    return warnings, computed
