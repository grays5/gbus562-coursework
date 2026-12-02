# Capstone: Wellness Task Sheet Assistant

GBUS 562 capstone. The assistant drafts an organized task sheet for one shift on the wellness and fitness floor of **Oakridge Wellness Center**, a fictional facility. It is for wellness directors and shift supervisors. The supervisor enters the shift hours, the staffing and the priority tasks. The assistant returns a **draft** sheet grounded in the center's fictional policies. A supervisor must review, correct and approve every sheet before any attendant uses it.

The proposal is in `proposal.md`.

**Status:** built and verified offline (42 of 42 checks pass, with no API calls; see `checks/offline-checks.txt`). Live testing with the Claude API has **not** been done yet, so `runs/log.jsonl` does not exist yet. The writeup and any business case figures will follow after real runs.

## What it does

1. **Validates the request** (date, shift hours, number of attendants, up to 12 priority tasks). It runs a **code-based input guardrail** that blocks attempts to override the instructions, reveal the configuration or skip supervisor review. A blocked request makes no model call.
2. **Calculates facts in code:**
   - the shift length
   - whether the opening procedure (starts before 5:30 AM) or the closing procedure (ends at or after 8:45 PM) applies
   - whether a break is required (only for shifts over 5 hours)
   - alerts for insufficient staffing, excessive workload, unsafe equipment, repair requests, medical requests and work outside the wellness floor
3. **Retrieves policy excerpts (RAG).** The five documents in `data/` are split into sections and indexed in a local **Chroma** vector database. The tool runs one search for the shift's routine work, one for staffing and breaks, one for the opening or closing procedure when it applies, and one for each priority task and the notes. It keeps up to 14 unique excerpts.
4. **Drafts the sheet with Claude (`claude-haiku-4-5`, one call).** The system prompt in `prompts/system_prompt.txt` sets the rules and the fixed template:
   - Shift Summary
   - Supervisor Alerts
   - Ranked Priority Tasks (P1/P2/P3)
   - Schedule by Attendant
   - Required Routine and Safety Checks
   - Workload Balance
   - Sources Used
   - Supervisor Review sign-off
5. **Checks the draft's format in code:**
   - the draft label and every section are present
   - every attendant position appears
   - no break is scheduled when none is required, and the required break is scheduled
   - no repair work appears
   - every code alert is shown
   - the sheet does not mark itself approved

   Any problems are added to the sheet under "Automated Check Warnings".
6. **Appends exactly one JSON line** to `runs/log.jsonl`.

## Course techniques

- **Prompt engineering.** A role, explicit rules and an exact Markdown output template keep every sheet consistent and ranked with P1/P2/P3. Facts calculated in code (breaks, procedures, alerts) are passed in a `<code_checks>` block so the model does not have to guess them.
- **RAG with a Chroma vector database.** The sheet's tasks, times and rules come from Oakridge's own documents rather than from the model's general knowledge. The sheet cites its sources.

## Files

| File | Purpose |
|---|---|
| `task_sheet.py` | Core logic, shared by every interface: validation, guardrail, code checks, Chroma RAG, the Claude call, output checks, run log. Also a command-line tool. |
| `app.py` | Streamlit interface (form, draft view, download button). |
| `colab_capstone.ipynb` | Google Colab notebook (for iPad). It uses the same core function. |
| `check_offline.py` | Offline verification. It makes no API calls and writes nothing to `runs/log.jsonl`. |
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

## How to run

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
