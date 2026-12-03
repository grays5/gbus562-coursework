# Capstone Writeup: Oakridge Wellness Center Task Sheet Assistant

## What I Built

I built the Wellness Task Sheet Assistant, a tool that drafts a task sheet for one shift on the wellness and fitness floor of Oakridge Wellness Center. The idea came from my own job as a wellness attendant at the YMCA, where a supervisor puts together a sheet before each shift listing floor walks, cleaning, restocking, member orientations and whatever extra jobs need doing that day. Building those sheets by hand takes time, and the sheets are not always consistent.

Oakridge Wellness Center is fictional, and so are its five policy documents (routine floor tasks, opening and closing procedures, task priority guidelines, equipment safety and reporting, and staffing and break guidelines). I wrote them for this project so that the tool would not use any confidential YMCA information or anyone's personal data. Staff only appear as positions such as Attendant 1 and Attendant 2.

A supervisor enters the date, the shift hours, the number of attendants and the priority tasks for the shift. The tool returns a draft sheet with a shift summary, supervisor alerts, ranked P1/P2/P3 priority tasks, a timed schedule for each attendant, required routine and safety checks, a workload balance, the sources used and a sign-off block. It runs in Streamlit, in a Google Colab notebook (which is how I tested it on my iPad) and from the command line. All three use the same core code, and every request adds one line to `capstone/runs/log.jsonl`.

## Why This Approach

**Techniques:** I used three techniques that each handle a different part of the problem.

- **Prompt engineering.** The system prompt gives Claude a role, explicit content and scheduling rules, and an exact Markdown template, so every sheet has the same sections in the same order. Facts the code has already worked out (shift length, whether the opening or closing procedure applies, whether a break is required, task minutes and alerts) are passed in a `<code_checks>` block so the model does not have to guess them.
- **Retrieval-augmented generation with Chroma.** The policy documents are split into sections and stored in a local Chroma vector database. For each request the tool searches for the shift's routine work, staffing and breaks, the opening or closing procedure when it applies, and each priority task, and gives the model up to 14 excerpts. This keeps the tasks, times and rules tied to Oakridge's documents instead of the model's general idea of what a gym does, and the sheet cites its sources.
- **Deterministic scheduling and validation in Python.** Live testing showed that the model was not reliable at fitting timed tasks into a shift, so the code now does that part. `schedule_plan.py` builds a feasible schedule framework: it reserves fixed blocks first (procedures, the Shift Handoff Note, every requested orientation at its exact time, required breaks), then the required routine tasks such as hourly floor walks and the zone clean, then the flexible priority tasks, and leaves the remaining time open for member service. `schedule_checks.py` then checks the model's draft in code for overlapping tasks, missing hourly floor walks, wrong task durations, dropped orientations, break rules and workload arithmetic. Any problem is listed for the supervisor under "Automated Check Warnings". A code-based guardrail also blocks requests that try to override the instructions or skip supervisor review before any model call is made.

**Human oversight:** Draft-only. Every sheet is labelled as a draft that requires supervisor review, ends with a blank sign-off block, and the tool flags it if the draft ever marks itself approved. The wellness director or shift supervisor must review, correct and approve the sheet before any attendant uses it. Approval matters because the sheet affects member safety (unsafe equipment, floor coverage, emergency stop clips, the AED check), because the supervisor knows things the tool does not (who is actually on shift, what happened earlier in the day), and because even the final version uses some assumptions, such as shortened task times, that only a supervisor should accept.

## Business Case

**Who uses it:** Wellness directors and shift supervisors who prepare the task sheet for each wellness floor shift and assign the attendants' work for that shift.

**Problem:** Supervisors spend time before every shift building task sheets by hand from routine task lists, shift details and priority guidelines, and the sheets often end up inconsistent or miss required tasks.

**Model:** Claude Haiku 4.5 (`claude-haiku-4-5`), which I chose in my Week 7 comparison.

**Prices used:** $1 per million input tokens and $5 per million output tokens.

**Cost per run:** about $0.010460 on average ($0.125521 in total across the 12 logged requests).

**Monthly volume:** an estimated 100 requests per month.

**Monthly cost:** about $1.05 in token costs (100 × $0.010460).

The monthly volume is my estimate, not measured usage. The cost per run is the average across all 12 logged requests, including the guardrail request that was blocked before any model call and therefore cost $0. The final version of the tool sends a longer prompt because it includes the schedule framework, so its per-request cost may be higher than this average. The final retest used 5,054 input tokens and 1,181 output tokens, which comes to about $0.010959.

## Example Run

This is the final corrected run, copied from `capstone/runs/log.jsonl` without editing its output.

- Timestamp: 2026-12-03T16:38:47+00:00
- Model: claude-haiku-4-5
- Input tokens: 5,054; output tokens: 1,181; seconds: 11.793
- Request: 2026-12-07, Morning shift (9:00 AM to 1:00 PM), 1 attendant. Priority tasks: "Equipment orientation for a new member at 10:00 AM"; "Equipment orientation for a new member at 11:30 AM"; "Organize the dumbbell rack".

Output:

```markdown
**DRAFT TASK SHEET - REQUIRES SUPERVISOR REVIEW**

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
| 9:10 AM | 9:15 AM | Restocking check (wipe dispensers and spray stations) | P3 |
| 9:20 AM | 9:50 AM | Detailed zone clean: Zone B, selectorized strength machines | P3 |
| 9:50 AM | 10:00 AM | Wipe-down of high-touch surfaces | P3 |
| 10:00 AM | 10:30 AM | Equipment orientation for a new member | P2 |
| 10:30 AM | 10:40 AM | Floor walk | P3 |
| 10:55 AM | 11:00 AM | Restocking check (midpoint of the shift) | P3 |
| 11:00 AM | 11:10 AM | Floor walk | P3 |
| 11:10 AM | 11:20 AM | Organizing round | P3 |
| 11:20 AM | 11:30 AM | Wipe-down of high-touch surfaces | P3 |
| 11:30 AM | 12:00 PM | Equipment orientation for a new member | P2 |
| 12:00 PM | 12:10 PM | Floor walk | P3 |
| 12:10 PM | 12:40 PM | Organize the dumbbell rack | P2 |
| 12:40 PM | 12:50 PM | Organizing round (end of shift, before handoff) | P3 |
| 12:50 PM | 1:00 PM | Shift Handoff Note | P3 |

## Required Routine and Safety Checks
- [ ] Floor walk (Attendant 1, 9:00 AM) [routine-floor-tasks.md]
- [ ] Floor walk (Attendant 1, 10:30 AM) [routine-floor-tasks.md]
- [ ] Floor walk (Attendant 1, 11:00 AM) [routine-floor-tasks.md]
- [ ] Floor walk (Attendant 1, 12:00 PM) [routine-floor-tasks.md]
- [ ] Log each floor walk on Floor Check Log [routine-floor-tasks.md]
- [ ] Confirm emergency stop clips attached on every treadmill (during floor walks) [routine-floor-tasks.md]
- [ ] Shift Handoff Note completed by 1:00 PM (Attendant 1) [routine-floor-tasks.md]

## Workload Balance
- Attendant 1: 220 minutes scheduled, 92% of shift time, 100% of all scheduled task time – Four floor walks, restocking checks, wipe-downs and zone clean (routine P3 work), plus two equipment orientations and dumbbell rack organizing (priority P2 work). Limited open time (8% of shift) for member service and floor coverage due to density of required tasks.

## Sources Used
- routine-floor-tasks.md: standard task times, floor walks, organizing equipment, restocking checks, wipe-downs, Shift Handoff Note
- equipment-safety-reporting.md: equipment orientations as P2 member-service tasks
- task-priority-guidelines.md: orientation spacing requirement for single attendant, workload balance
- staffing-break-guidelines.md: no break required for 4-hour shift

## Supervisor Review
- Reviewed by: ____________
- Changes made: ____________
- Approved for use (yes/no): ____________ Date/time: ____________
```

The tool's code checks found no warnings in this draft, so no "Automated Check Warnings" section was added.

## Reflection

**Failed run:** 2026-12-02T16:02:00+00:00

**What went wrong:** The request was a Morning shift with one attendant, orientations at 10:00 AM and 11:30 AM, and organizing the dumbbell rack. The draft gave Attendant 1 overlapping assignments, including a floor walk during an orientation and the dumbbell rack running into the Shift Handoff Note. It calculated two 30-minute orientations as 90 minutes, added a workload alert based on that wrong number, and then dropped the 11:30 AM orientation even though it was 90 minutes after the first one. Some hourly floor walks were missing and the workload percentages were wrong. My original format checks passed it anyway, because they only checked that the sections were present.

**How I fixed it:** First I made the prompt and two policy documents more explicit, with standard task times, separate Start and End columns and a fixed workload line, and I added deterministic validation in Python that flags overlaps, missing floor walks, wrong durations, dropped orientations and workload math. An intermediate retest (2026-12-03T16:13:42+00:00) kept both orientations and got the math right, but it still missed the 11:00 AM floor walk, gave the zone clean 15 minutes instead of 30 and stretched other tasks to fill 100% of the shift. So I moved the scheduling itself into Python: the code now builds a feasible schedule framework, checks it with the same validator, and gives it to the model to copy.

**Fixed run:** 2026-12-03T16:38:47+00:00

The fixed run used exactly the same input as the failed run. It kept both orientations at their requested times, had no overlaps, put a floor walk in every hour, gave the zone clean its full 30 minutes and reported the workload correctly, and the code checks found nothing to flag.

The tool still has real limitations:

- **Shortened routine tasks.** This shift does not fit at the standard task times, so the framework shortened the wipe-downs, restocking checks, organizing rounds and handoff note, which the priority guidelines allow when a shift is short on time. The shortened lengths are my own assumption, not policy, so a supervisor has to confirm them.
- **Limited member-service time.** Only 20 minutes (8% of the shift) are left open for member questions and floor coverage, well below the 25% the framework aims for. Two orientations, an extra task and all the routine work are a lot for one attendant in four hours.
- **Missing Supervisor Alert.** The final draft says "None" under Supervisor Alerts, even though the low member-service time and the shortened task times are exactly what the supervisor needs to see. They only show up in the Workload Balance summary. The code did not raise an alert for them, so the model had nothing to copy and the validator had nothing to check. A supervisor reading only the alerts would miss them.
- **Narrow testing.** The final version was retested live on one request. The other request types were checked offline against the code, not with new live runs.
- **Edge cases.** Some unusual shifts, such as five or more attendants who all need breaks, cannot be scheduled within the rules. The tool flags them instead of solving them.

The tool is much more reliable than my first version, but it is still a drafting aid, and the supervisor's review is what makes the sheet safe to use.
