"""schedule_plan.py - a feasible schedule framework calculated in code (no model calls).

Live testing showed that the model can follow the scheduling rules but still misplaces work when
it has to fit everything into the shift itself (a missing floor walk, a 15-minute zone clean, and
every minute of the shift filled with stretched tasks). This module therefore builds the schedule
skeleton in code and gives it to the model, which writes the task sheet around it.

Order of reservation:

  1. fixed blocks: the opening or closing procedure, the Shift Handoff Note at the end of the
     shift, every requested orientation at its exact requested time, and required breaks;
  2. required routine work (RT-01): one 10-minute floor walk starting in every 60-minute period,
     restocking checks at the start and the midpoint, a wipe-down of high-touch surfaces in every
     2-hour block, the 30-minute detailed zone clean, organizing rounds (one at the end of the
     shift before handoff), and the reporting steps for unsafe equipment (P1);
  3. flexible priority tasks (P2): supervisor-assigned tasks and orientations without a set time.
     They are fitted into the time left. A flexible task that does not fit is not placed, and a
     [WORKLOAD] alert says so; required work is never dropped to make room for it.

Time that is not reserved is left open on purpose for member service and floor coverage (PG-03
counts member questions as P2 member service). If the standard RT-01 task times leave less than
MEMBER_SERVICE_TARGET_PERCENT of an attendant's shift open, or do not fit at all, the framework
uses shortened times for the shortenable P3 tasks, as PG-03 allows ("If a shift is short on time,
P3 tasks are shortened, not removed"). Floor walks, the zone clean, orientations and breaks always
keep their policy times. The shortened times are the tool's own assumption and are labelled as
such for the supervisor.

The framework is checked with schedule_checks.validate_schedule() before it is used.
"""

import math
import re

import schedule_checks as sc
from schedule_checks import fmt_time

STEP = 5                              # minutes; every block starts on a 5-minute grid from the shift start
FLOOR_OPENS = 5 * 60 + 30             # 5:30 AM (OC-02)
FLOOR_CLOSES = 20 * 60 + 45           # 8:45 PM (OC-02)
CLOSING_DONE = 21 * 60                # closing procedure runs 8:45 to 9:00 PM (OC-02)
STANDARD_TIMES = {"wipe": 15, "restock": 10, "organize": 15, "handoff": 15}   # RT-01
SHORTENED_TIMES = {"wipe": 10, "restock": 5, "organize": 10, "handoff": 10}   # tool assumption under PG-03
MEMBER_SERVICE_TARGET_PERCENT = 25    # open time the framework tries to keep per attendant
ORGANIZING_ROUNDS = 2                 # "at least twice per shift"; one of them at the end (RT-01)
NODE_LIMIT = 4000                     # search budget per attendant
CANDIDATES_PER_TASK = 10

ZONES = [  # (shift starts before, zone) - RT-01 zone cleaning rotation
    (9 * 60, "Zone A, cardio row"),
    (13 * 60, "Zone B, selectorized strength machines"),
    (17 * 60, "Zone C, free weights, benches and racks"),
    (24 * 60, "Zone D, stretching area, mats and functional training area"),
]


def _zone(start):
    return next(z for limit, z in ZONES if start < limit)


def _clean_text(text, limit=80):
    text = re.sub(r"\s+", " ", str(text)).replace("|", "/").strip()
    return text if len(text) <= limit else text[: limit - 3].rstrip() + "..."


def _task_name(item, number):
    """Supervisor task text, unless it contains words the checks read as another kind of task."""
    name = _clean_text(item["task"])
    probe = {"task": name, "level": "P2"}
    if sc.kind_of(probe) != "other" or sc.routine_kind(name):
        return f"Supervisor-assigned priority task {number} (see Ranked Priority Tasks)"
    return name


class _Plan:
    def __init__(self, positions, start, end):
        self.start, self.end = start, end
        self.rows = {p: [] for p in positions}
        self.unplaced = []

    def free(self, pos, s, e):
        if s < self.start or e > self.end or e <= s:
            return False
        return all(e <= r["start"] or r["end"] <= s for r in self.rows[pos])

    def add(self, pos, s, minutes, task, level, need=None):
        row = {"start": s, "end": s + minutes, "task": task, "level": level}
        if need is not None:
            row["need"] = need  # movable: placed by the search, not a fixed block
        self.rows[pos].append(row)
        return row

    def minutes(self, pos):
        return sum(r["end"] - r["start"] for r in self.rows[pos] if r["level"] != "Break")

    def grid(self, lo, hi):
        """5-minute grid starts from lo to hi inclusive, aligned to the shift start."""
        first = self.start + math.ceil(max(lo - self.start, 0) / STEP) * STEP
        return range(first, hi + 1, STEP)


def _need(kind, minutes, lo, hi, target, task, level, required=True):
    return {"kind": kind, "minutes": minutes, "lo": lo, "hi": hi, "target": target,
            "task": task, "level": level, "required": required}


# ------------------------------------------------------------------ search


def _candidates(plan, pos, need, busy):
    out = []
    for t in plan.grid(need["lo"], min(need["hi"], plan.end - need["minutes"])):
        e = t + need["minutes"]
        if all(e <= s or f <= t for s, f in busy):
            adjacent = t == plan.start or e == plan.end or any(f == t or s == e for s, f in busy)
            out.append((abs(t - need["target"]) + (0 if adjacent else 10), t))
    out.sort()
    return [t for _, t in out[:CANDIDATES_PER_TASK]]


def _solve(plan, pos, needs):
    """Depth-first search for start times of needs for one attendant. Returns [(need, start)] or None."""
    busy = [(r["start"], r["end"]) for r in plan.rows[pos]]
    # floor walks first (RT-01: a floor walk at the start of the shift and then hourly), then the
    # tightest time windows and the longest tasks
    order = sorted(needs, key=lambda n: (n["kind"] != "walk", n["hi"] - n["lo"], -n["minutes"]))
    placed, nodes = [], [0]

    def open_minutes():
        return (plan.end - plan.start) - sum(f - s for s, f in busy)

    def rec(i):
        if i == len(order):
            return True
        nodes[0] += 1
        if nodes[0] > NODE_LIMIT or sum(n["minutes"] for n in order[i:]) > open_minutes():
            return False
        need = order[i]
        for t in _candidates(plan, pos, need, busy):
            busy.append((t, t + need["minutes"]))
            placed.append((need, t))
            if rec(i + 1):
                return True
            busy.pop()
            placed.pop()
        return False

    return list(placed) if rec(0) else None


def _place_all(plan, assigned):
    """Place each attendant's needs. Flexible needs that do not fit move to another attendant or are unplaced."""
    leftovers = []
    for pos, needs in assigned.items():
        required = [n for n in needs if n["required"]]
        flexible = [n for n in needs if not n["required"]]
        result = _solve(plan, pos, required + flexible)
        while result is None and flexible:
            leftovers.append(flexible.pop())
            result = _solve(plan, pos, required + flexible)
        if result is None:  # required work alone does not fit: place what fits, one at a time
            result = []
            for need in sorted(required, key=lambda n: (n["hi"] - n["lo"], -n["minutes"])):
                found = _solve(plan, pos, [need] + [n for n, _ in result])
                if found is None:
                    plan.unplaced.append(f"{need['task']} ({need['minutes']} minutes)")
                else:
                    result = found
        for need, t in result:
            plan.add(pos, t, need["minutes"], need["task"], need["level"], need)
    for need in leftovers:  # try the other attendants, least loaded first
        for pos in sorted(plan.rows, key=plan.minutes):
            found = _solve(plan, pos, [need])
            if found:
                plan.add(pos, found[0][1], need["minutes"], need["task"], need["level"], need)
                break
        else:
            plan.unplaced.append(f"{need['task']} ({need['minutes']} minutes)")


def _rebalance(plan):
    """Move searched (not fixed) tasks from the busiest attendant until no one has more than 60% (PG-03)."""
    if len(plan.rows) < 2:
        return
    for _ in range(20):
        total = sum(plan.minutes(p) for p in plan.rows)
        heavy = max(plan.rows, key=plan.minutes)
        if not total or 100 * plan.minutes(heavy) / total <= sc.MAX_SHARE_PERCENT:
            return
        light = min(plan.rows, key=plan.minutes)
        movable = sorted((r for r in plan.rows[heavy] if "need" in r), key=lambda r: r["end"] - r["start"])
        for row in movable:
            found = _solve(plan, light, [row["need"]])
            if found:
                plan.rows[heavy].remove(row)
                plan.add(light, found[0][1], row["end"] - row["start"], row["task"], row["level"], row["need"])
                break
        else:
            return


# ------------------------------------------------------------------ building one plan


def _build(checks, times):
    S, E = checks["start_min"], checks["end_min"]
    L = E - S
    positions = [p for p in checks["positions"] if p != "Unassigned"]
    plan = _Plan(positions, S, E)
    lead, second = positions[0], (positions[1] if len(positions) > 1 else None)
    notes = []

    # 1. fixed blocks: procedures and the Shift Handoff Note
    if checks["opening_procedure"]:
        stop = min(FLOOR_OPENS, E - min(times["handoff"], L))  # leave room for the Shift Handoff Note
        if second:
            plan.add(lead, S, stop - S, "Opening procedure steps 1 to 4: lights and ventilation, AED and first aid "
                     "kit, cardio machine start and stop check, Out of Order tags", "P1")
            plan.add(second, S, stop - S, "Opening procedure steps 5 to 7: fill wipe dispensers and spray stations, "
                     "set out towels, open the floor at 5:30 AM", "P2")
        else:
            plan.add(lead, S, stop - S, "Opening procedure steps 1 to 7: lights, AED and first aid kit, cardio "
                     "machine check, Out of Order tags, dispensers, towels, open the floor at 5:30 AM", "P1")
    if checks["closing_procedure"]:
        cs = FLOOR_CLOSES
        walk_end = cs + sc.FLOOR_WALK_MINUTES
        if walk_end <= E:
            plan.add(lead, cs, sc.FLOOR_WALK_MINUTES, "Final floor walk: confirm all members have left the floor "
                     "(closing procedure step 1)", "P1")
        after = max(walk_end, S) if walk_end <= E else cs
        if second:
            plan.add(second, cs, min(E, CLOSING_DONE) - cs, "Closing procedure steps 2 to 5 and 7: power down cardio "
                     "machines, wipe consoles, re-rack weights, collect towels, lights off and fire exits clear", "P1")
            h_start = max(after, E - times["handoff"])
            plan.add(lead, h_start, E - h_start, "Shift Handoff Note (closing procedure step 6)", "P3")
        elif E - after <= times["handoff"]:
            plan.add(lead, after, E - after, "Closing procedure steps 2 to 7, including the Shift Handoff Note", "P1")
        else:
            h_start = E - times["handoff"]
            plan.add(lead, after, h_start - after, "Closing procedure steps 2 to 5 and 7: power down, wipe "
                     "consoles, re-rack, towels, lights off and fire exits clear", "P1")
            plan.add(lead, h_start, times["handoff"], "Shift Handoff Note (closing procedure step 6)", "P3")
    else:
        h = min(times["handoff"], L)
        plan.add(lead, E - h, h, "Shift Handoff Note", "P3")

    # 2. fixed blocks: requested orientations at their exact times
    placed_orientations = []
    for t in checks["orientation_times"]:
        if not S <= t < E:
            continue  # the code already raised a [CONFLICT] alert
        if t + sc.ORIENTATION_MINUTES > E:
            plan.unplaced.append(f"orientation requested at {fmt_time(t)} (it would end after the shift)")
            continue
        if len(positions) == 1 and any(abs(t - o) < 60 for o in placed_orientations):
            plan.unplaced.append(f"orientation requested at {fmt_time(t)} (less than 60 minutes after another "
                                 "orientation with one attendant, PG-03)")
            continue
        free = [p for p in positions if plan.free(p, t, t + sc.ORIENTATION_MINUTES)]
        if not free:
            plan.unplaced.append(f"orientation requested at {fmt_time(t)} (no attendant is free then)")
            continue
        pos = min(free, key=lambda p: (sum("orientation" in r["task"].lower() for r in plan.rows[p]), plan.minutes(p)))
        plan.add(pos, t, sc.ORIENTATION_MINUTES, f"Equipment orientation for a new member (requested "
                 f"{fmt_time(t)})", "P2")
        placed_orientations.append(t)

    # 3. the end-of-shift organizing round, just before handoff (the closing procedure covers it at closing)
    rounds_left = ORGANIZING_ROUNDS
    if not checks["closing_procedure"]:
        pos = second or lead
        handoff_start = min(r["start"] for r in plan.rows[lead] if "Handoff" in r["task"])
        latest = (E if second else handoff_start) - times["organize"]
        for t in sorted(plan.grid(max(S, latest - 60), latest), reverse=True):
            if plan.free(pos, t, t + times["organize"]):
                plan.add(pos, t, times["organize"], "Organizing round (end of shift, before handoff)", "P3")
                rounds_left -= 1
                break

    # 4. required breaks: 30 minutes between hour 2 and hour 4, not overlapping
    if checks["break_required"]:
        taken = []
        for pos in positions:
            for t in plan.grid(S + 120, S + 240 - sc.BREAK_MINUTES):
                e = t + sc.BREAK_MINUTES
                if plan.free(pos, t, e) and all(e <= a or b <= t for a, b in taken):
                    plan.add(pos, t, sc.BREAK_MINUTES, "Break", "Break")
                    taken.append((t, e))
                    break
            else:
                plan.unplaced.append(f"30-minute break for {pos}")

    # 5. required routine work and flexible tasks, assigned to attendants and then timed
    def any_room(pos, need):
        return any(plan.free(pos, t, t + need["minutes"])
                   for t in plan.grid(need["lo"], min(need["hi"], E - need["minutes"])))

    assigned = {p: [] for p in positions}
    load = {p: plan.minutes(p) for p in positions}
    walks = {p: sum("floor walk" in r["task"].lower() for r in plan.rows[p]) for p in positions}

    def assign(need, by_walks=False):
        options = [p for p in positions if any_room(p, need)] or positions
        pos = min(options, key=lambda p: ((walks[p] if by_walks else 0), load[p]))
        assigned[pos].append(need)
        load[pos] += need["minutes"]
        if by_walks:
            walks[pos] += 1

    existing_walks = [r["start"] for rows in plan.rows.values() for r in rows if "floor walk" in r["task"].lower()]
    for p_start, p_end in checks["floor_walk_periods"]:
        if any(p_start <= s < p_end for s in existing_walks):
            continue
        assign(_need("walk", sc.FLOOR_WALK_MINUTES, p_start, p_end - 1, p_start, "Floor walk", "P3"), by_walks=True)

    mid = S + (L // 2) // STEP * STEP
    breakdown = checks.get("task_breakdown", [])
    for number, item in enumerate(breakdown, 1):  # P1 reporting steps come first among the rest
        if item.get("category") == "unsafe":
            assign(_need("report", item["minutes"], S, E, S, f"Unsafe equipment reporting steps for priority task "
                         f"{number}: stop use, Out of Order tag, block off, Equipment Issue Report, tell the "
                         "supervisor", "P1"))
    assign(_need("restock", times["restock"], S, S + 45, S, "Restocking check (wipe dispensers and spray stations)", "P3"))
    if L >= 120:
        assign(_need("restock", times["restock"], mid - 30, mid + 30, mid,
                     "Restocking check (midpoint of the shift)", "P3"))
    for k in range(max(1, math.ceil(L / 120))):
        lo, hi = S + 120 * k, min(S + 120 * (k + 1), E)
        assign(_need("wipe", times["wipe"], lo, hi - times["wipe"], lo + 45, "Wipe-down of high-touch surfaces", "P3"))
    assign(_need("zone", sc.ZONE_CLEAN_MINUTES, S, E, S + L // 3, f"Detailed zone clean: {_zone(S)}", "P3"))
    for k in range(rounds_left):
        assign(_need("organize", times["organize"], S, E, mid + 30 - 60 * k, "Organizing round", "P3"))
    for number, item in enumerate(breakdown, 1):
        category = item.get("category", "task")
        if category == "orientation":
            for _ in range(item.get("untimed_orientations", 0)):
                assign(_need("p2", sc.ORIENTATION_MINUTES, S, E, S + L // 4, "Equipment orientation for a new member "
                             "(no time requested)", "P2", required=False))
        elif category == "task":
            assign(_need("p2", item["minutes"], S, E, S + L // 4, _task_name(item, number), "P2", required=False))
        elif category == "excluded":
            notes.append(f"Priority task {number} is not scheduled: it is outside the wellness floor's scope "
                         "(see the alerts).")

    _place_all(plan, assigned)
    _rebalance(plan)
    for rows in plan.rows.values():
        rows.sort(key=lambda r: (r["start"], r["end"]))
    return plan, notes


# ------------------------------------------------------------------ public


def render_rows(rows):
    lines = ["| Start | End | Task | Level |", "|---|---|---|---|"]
    lines += [f"| {fmt_time(r['start'])} | {fmt_time(r['end'])} | {r['task']} | {r['level']} |" for r in rows]
    return "\n".join(lines)


def workload_lines(workload):
    return [f"{name}: {w['minutes']} minutes scheduled, {w['percent_of_shift']}% of shift time, "
            f"{w['share_of_total']}% of all scheduled task time" for name, w in workload.items()]


def as_sheet(framework, facts):
    """The framework as a minimal task sheet, so the same validator that checks the model can check it."""
    alerts = "\n".join(f"- {a}" for a in facts["alerts"]) or "None"
    parts = ["## Supervisor Alerts", alerts, "", "## Schedule by Attendant"]
    for pos, rows in framework["rows"].items():
        parts += [f"### {pos}", render_rows(rows), ""]
    parts += ["## Workload Balance"] + [f"- {line} - framework" for line in workload_lines(framework["workload"])]
    return "\n".join(parts) + "\n"


def build_framework(checks):
    """Build the framework for the facts from task_sheet.code_checks().

    Returns a dict: rows (per attendant), times ('standard' or 'shortened'), workload, member_service,
    unplaced, notes, alerts (extra code alerts) and self_check (validator warnings; empty when feasible).
    """
    positions = [p for p in checks["positions"] if p != "Unassigned"]
    if not positions:
        return {"rows": {}, "times": None, "workload": {}, "member_service": {}, "unplaced": [], "alerts": [],
                "notes": ["No attendants are scheduled, so no schedule framework was built."], "self_check": []}
    L = checks["end_min"] - checks["start_min"]
    break_minutes = sc.BREAK_MINUTES if checks["break_required"] else 0

    def summarize(mode, times):
        plan, notes = _build(checks, times)
        plan.rows = {p: [{k: v for k, v in r.items() if k != "need"} for r in rows] for p, rows in plan.rows.items()}
        workload = sc.compute_workload({p: {"rows": rows} for p, rows in plan.rows.items()}, L)
        open_minutes = {p: L - break_minutes - workload[p]["minutes"] for p in positions}
        service = {p: {"minutes": m, "percent_of_shift": round(100 * m / L) if L else 0} for p, m in open_minutes.items()}
        return {"rows": plan.rows, "times": mode, "workload": workload, "member_service": service,
                "unplaced": plan.unplaced, "notes": notes}

    standard = summarize("standard", STANDARD_TIMES)
    meets = all(s["percent_of_shift"] >= MEMBER_SERVICE_TARGET_PERCENT for s in standard["member_service"].values())
    if not standard["unplaced"] and meets:
        chosen = standard
    else:
        shortened = summarize("shortened", SHORTENED_TIMES)
        chosen = shortened if (not shortened["unplaced"] or len(shortened["unplaced"]) <= len(standard["unplaced"])) \
            else standard
        if chosen is shortened:
            reason = ("the standard times do not fit" if standard["unplaced"] else
                      f"the standard times leave less than {MEMBER_SERVICE_TARGET_PERCENT}% of the shift for member service")
            chosen["notes"].insert(0, f"Shortened P3 task times are used because {reason}. PG-03: \"If a shift is short "
                                   "on time, P3 tasks are shortened, not removed.\" Shortened times (the tool's "
                                   "assumption, for the supervisor to confirm): wipe-down 10, restocking check 5, "
                                   "organizing round 10, Shift Handoff Note 10 minutes.")
    low = [f"{p} ({s['minutes']} minutes, {s['percent_of_shift']}%)" for p, s in chosen["member_service"].items()
           if s["percent_of_shift"] < MEMBER_SERVICE_TARGET_PERCENT]
    if low:
        chosen["notes"].append(f"Open time for member service is below the {MEMBER_SERVICE_TARGET_PERCENT}% target for "
                               + ", ".join(low) + ", because the required routine work and the priority tasks fill "
                               "most of the shift.")
    chosen["alerts"] = []
    if chosen["unplaced"]:
        chosen["alerts"].append("[WORKLOAD] The schedule calculated by code could not fit: "
                                + "; ".join(chosen["unplaced"]) + ". The supervisor must decide what moves to the "
                                "next shift (SB-05).")
    facts = dict(checks, alerts=list(checks["alerts"]) + chosen["alerts"])
    chosen["self_check"], _ = sc.validate_schedule(as_sheet(chosen, facts), facts)
    return chosen


def render_for_prompt(framework):
    """The <schedule_framework> block for the user message."""
    if not framework["rows"]:
        return "\n".join(framework["notes"])
    times = ("standard RT-01 task times" if framework["times"] == "standard"
             else "shortened P3 task times (see notes)")
    parts = [f"Calculated by code with {times}. Fixed blocks (procedures, Shift Handoff Note, requested "
             "orientations, breaks) and required routine tasks were reserved first, then the flexible priority tasks. "
             "This framework passed the tool's own schedule checks"
             + ("." if not framework["self_check"] else " with these warnings: " + "; ".join(framework["self_check"]))]
    for pos, rows in framework["rows"].items():
        parts += ["", f"### {pos}", render_rows(rows)]
    parts += ["", "Workload Balance numbers for this framework:"]
    parts += [f"- {line}" for line in workload_lines(framework["workload"])]
    parts += ["", "Open time left for member service and floor coverage (not scheduled on purpose):"]
    parts += [f"- {p}: {s['minutes']} minutes ({s['percent_of_shift']}% of the shift)"
              for p, s in framework["member_service"].items()]
    if framework["unplaced"]:
        parts += ["", "Not placed (do not schedule; covered by the WORKLOAD alert): " + "; ".join(framework["unplaced"])]
    if framework["notes"]:
        parts += ["", "Notes:"] + [f"- {n}" for n in framework["notes"]]
    return "\n".join(parts)
