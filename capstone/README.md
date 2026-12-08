# Capstone: Wellness Task Sheet Assistant

GBUS 562 capstone. The assistant drafts an organized task sheet for one shift on the wellness and fitness floor of **Oakridge Wellness Center**, a fictional facility. It is for wellness directors and shift supervisors. The supervisor enters the shift hours, the staffing and the priority tasks. The assistant returns a **draft** sheet grounded in the center's fictional policies. A supervisor must review, correct and approve every sheet before any attendant uses it.

The proposal is in `proposal.md`.

**Status:**
- **December 2:** 10 genuine requests were run in Google Colab. Their original log is `runs/log.jsonl`, which is never edited.
- **Live testing found these problems:**
  - overlapping tasks for one attendant
  - two 30-minute orientations counted as 90 minutes
  - the 11:30 AM orientation dropped although it was 90 minutes after the 10:00 AM one
  - missing hourly floor walks
  - wrong workload percentages
  - `~` breaking the Markdown
- **December 3:** the prompt, two policy documents and the code facts were made more explicit, and deterministic schedule validation was added (`schedule_checks.py`). Offline checks passed 76 of 76 at that point.
- **December 3 retest (run 11 in the log):** both orientations were kept, there were no overlaps and the workload math was correct. The validator still flagged a missing 11:00 AM to 12:00 PM floor walk and a 15-minute zone clean, and the draft filled 100% of the shift with stretched tasks (a 50-minute restocking check, a 35-minute organizing round).
- **December 3 fix:** the schedule skeleton is now calculated in code (`schedule_plan.py`) and given to the model. Fixed blocks (procedures, Shift Handoff Note, requested orientations, breaks) and required routine tasks are reserved first, then flexible priority tasks; the rest is left open for member service. When the standard RT-01 times do not fit or leave less than 25% open time, shortened P3 times are used, as PG-03 allows (the shortened lengths are the tool's assumption, shown to the supervisor). Validation now also flags a wipe-down, restocking check or organizing round longer than its RT-01 time. Offline checks pass 103 of 103.
- **December 3 final retest (run 12 in the log, 2026-12-03T16:38:47+00:00):** the same request as the failed run produced a draft with both orientations at their requested times, no overlaps, a floor walk in every hour, a 30-minute zone clean and correct workload numbers. The code checks found no warnings. Remaining limitations (shortened routine task times, only 8% open time for member service, and no Supervisor Alert about either) are described in `writeup.md`.
- **Writeup:** `writeup.md`.
- **Demo:** the video is linked under Demo below.

## What It Does

The assistant takes a supervisor's shift request (date, start and end time, number of attendants, priority tasks and notes) and returns a draft task sheet for the wellness and fitness floor. It validates the request and blocks attempts to override its instructions before any model call. Next it calculates the shift facts and a feasible schedule framework in Python, then retrieves the relevant Oakridge policy excerpts from a Chroma vector database. Claude Haiku 4.5 then writes the sheet in a fixed template. Finally, deterministic code checks the draft for overlaps, missing floor walks, wrong durations, dropped orientations, break rules and workload math. Every sheet is a draft for a supervisor to review and approve, and every request is logged. Step by step:


1. **Validates the request** (date, shift hours, number of attendants, up to 12 priority tasks). It runs a **code-based input guardrail** that blocks attempts to override the instructions, reveal the configuration or skip supervisor review. A blocked request makes no model call.
2. **Calculates facts in code:**
   - the shift length
   - whether the opening procedure (starts before 5:30 AM) or the closing procedure (ends at or after 8:45 PM) applies
   - whether a break is required (only for shifts over 5 hours)
   - alerts for insufficient staffing, excessive workload, unsafe equipment, repair requests, medical requests and work outside the wellness floor
3. **Retrieves policy excerpts (RAG).** The five documents in `data/` are split into sections and indexed in a local **Chroma** vector database. The tool runs one search for the shift's routine work, one for staffing and breaks, one for the opening or closing procedure when it applies, and one for each priority task and the notes. It keeps up to 14 unique excerpts.
4. **Drafts the sheet with Claude (`claude-haiku-4-5`, one call).** The code also passes facts it has already calculated: the minutes for each priority task, the requested orientation times and how far apart they are, and the hourly periods that each need a floor walk. The system prompt in `prompts/system_prompt.txt` sets the rules and the fixed template:
   - Shift Summary
   - Supervisor Alerts
   - Ranked Priority Tasks (P1/P2/P3)
   - Schedule by Attendant
   - Required Routine and Safety Checks
   - Workload Balance
   - Sources Used
   - Supervisor Review sign-off
5. **Checks the draft in code** (`task_sheet.check_output` and `schedule_checks.py`). Any `~` is removed first, because Markdown can turn it into strikethrough. Then the code parses the tables and checks:
   - the draft label and every section are present
   - every attendant position appears
   - no repair work appears, and the sheet does not mark itself approved
   - every code alert is shown, and every alert line uses a `[TYPE]` tag
   - every scheduled task has an explicit Start and End time inside the shift
   - no attendant has overlapping tasks
   - a floor walk starts in every hourly period
   - standard task times are used (orientation 30, floor walk 10, zone clean 30 and break 30 minutes; the Shift Handoff Note takes up to 15 minutes and ends at the shift end)
   - every requested orientation is scheduled at its requested time, and with one attendant orientations start at least 60 minutes apart
   - breaks appear only when required and do not overlap
   - the Workload Balance minutes and percentages match the schedule, and no attendant has more than 60% of the task time
   - a WORKLOAD alert the code's calculation does not support is flagged

   Problems are listed for the supervisor under "Automated Check Warnings". Nothing else is changed automatically.
6. **Appends exactly one JSON line** to `runs/log.jsonl`.

## Course techniques

- **Prompt engineering.** A role, explicit rules and an exact Markdown output template keep every sheet consistent and ranked with P1/P2/P3. Facts calculated in code (breaks, procedures, alerts) are passed in a `<code_checks>` block so the model does not have to guess them.
- **RAG with a Chroma vector database.** The sheet's tasks, times and rules come from Oakridge's own documents rather than from the model's general knowledge. The sheet cites its sources.

## Files

| File | Purpose |
|---|---|
| `task_sheet.py` | Core logic, shared by every interface: validation, guardrail, code checks, Chroma RAG, the Claude call, output checks, run log. Also a command-line tool. |
| `schedule_plan.py` | Builds a feasible schedule framework in code (fixed blocks and routine tasks first, flexible tasks after, open time for member service) and checks it with the validator. |
| `schedule_checks.py` | Deterministic schedule validation: time format, overlaps, floor walks, durations, orientations, breaks and workload arithmetic. |
| `writeup.md` | Capstone writeup: what I built, approach, business case, example run and reflection. |
| `app.py` | Streamlit interface (form, draft view, download button). |
| `colab_capstone.ipynb` | Google Colab notebook (for iPad). It uses the same core function. |
| `check_offline.py` | Offline verification and regression tests. It makes no API calls, reads `runs/log.jsonl` without changing it, and checks the file's fingerprint. |
| `checks/offline-checks.txt` | Output of the latest offline check run. |
| `prompts/system_prompt.txt` | System prompt and output template. |
| `data/*.md` | Five fictional Oakridge documents: routine floor tasks, opening and closing procedures, task priority guidelines, equipment safety and reporting, staffing and break guidelines. |
| `sample-requests/*.json` | Five fictional shift requests (typical, one attendant, unsafe equipment with repair and medical requests, long shift with one attendant, guardrail test). |
| `requirements.txt` | `anthropic`, `chromadb` (vector database), `streamlit`. |
| `runs/log.jsonl` | Run log. It is created and appended only by the tool and never edited by hand. |
| `chroma/` | Generated vector database. It is rebuilt automatically when a document changes and is excluded from Git. |

## Run log

Every request the tool handles appends one line with exactly seven fields:

- `timestamp`
- `model`
- `input`
- `output`
- `input_tokens`
- `output_tokens`
- `seconds`

Tokens and seconds are totals across every Claude call made for that request. Each drafted request uses one call, so a blocked or invalid request logs 0 tokens and 0 seconds. Failed API calls are also logged. A setup error, such as a missing `API-Key.txt`, stops before the request is handled and writes nothing. The file is opened in append mode only.

## API key

The tool reads `API-Key.txt` from the folder **above** the repository and keeps the key in memory only. It never prints, logs or writes the key. `API-Key.txt` is also listed in `.gitignore`.

## Demo

Demo video (3 to 5 minutes): [Wellness Task Sheet Assistant demo on YouTube](https://youtu.be/f8xI5Nepo-Q)

> **Screenshot pending:** `demo-screenshot.png` has not been added to this folder yet. Once it is, this line will be replaced with:
> `![Wellness Task Sheet Assistant demo screenshot](demo-screenshot.png)`

## How to Run

On a computer, from the repository root:

```bash
pip install -r capstone/requirements.txt
```

```bash
streamlit run capstone/app.py
```

Command line:

```bash
python capstone/task_sheet.py --request capstone/sample-requests/01-opening-two-attendants.json
```

```bash
python capstone/task_sheet.py --date 2026-12-07 --start 09:00 --end 13:00 --attendants 1 --task "Equipment orientation for a new member at 10:00 AM"
```

Offline checks (no API calls):

```bash
python capstone/check_offline.py
```

On an iPad, use Google Colab:

1. Open `capstone/colab_capstone.ipynb` in Colab.
2. Upload `API-Key.txt` to `/content` with the Files panel. This is the folder above the cloned repository.
3. Run the cells in order.
4. Download the log with the download cell and add it to the repository unchanged.
5. Run the last cell to delete the key file.

The first request downloads Chroma's default embedding model, about 80 MB, and builds the database.

## Data

All data in `data/` and `sample-requests/` is fictional and labelled as fictional. Staff appear only as positions (Attendant 1, Attendant 2). The tool contains no confidential organizational information and no real people's personal information.
