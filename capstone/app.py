"""app.py - Streamlit interface for the Wellness Task Sheet Assistant.

Run from the repository root:
    streamlit run capstone/app.py

It calls the same generate_task_sheet() function as the command line and the Colab notebook,
so every request is logged once to capstone/runs/log.jsonl by the tool itself.
"""

import sys
from datetime import date, time as dtime
from pathlib import Path

import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parent))
import task_sheet as ts  # noqa: E402

st.set_page_config(page_title="Wellness Task Sheet Assistant", layout="centered")
st.title("Wellness Task Sheet Assistant")
st.caption("Oakridge Wellness Center (fictional), wellness and fitness floor. "
           f"Model: {ts.MODEL}. Every task sheet is a DRAFT that a supervisor must review and approve.")

presets = list(ts.STANDARD_SHIFTS) + ["Custom"]
shift = st.selectbox("Shift", presets, index=0)
default_start, default_end = ts.STANDARD_SHIFTS.get(shift, ("05:00", "09:00"))

with st.form("request"):
    shift_date = st.date_input("Shift date", value=date.today())
    col1, col2 = st.columns(2)
    start = col1.time_input("Start", value=dtime.fromisoformat(default_start), step=900,
                            disabled=shift != "Custom")
    end = col2.time_input("End", value=dtime.fromisoformat(default_end), step=900,
                          disabled=shift != "Custom")
    attendants = st.number_input("Wellness attendants on shift", min_value=0,
                                 max_value=ts.MAX_ATTENDANTS, value=2, step=1)
    tasks = st.text_area("Priority tasks (one per line)",
                         placeholder="Equipment orientation for a new member at 10:00 AM\nRestock cleaning wipes")
    notes = st.text_area("Supervisor notes (optional)")
    submitted = st.form_submit_button("Draft task sheet")

if submitted:
    request = {
        "date": shift_date.isoformat(),
        "shift": shift,
        "start": start.strftime("%H:%M") if shift == "Custom" else default_start,
        "end": end.strftime("%H:%M") if shift == "Custom" else default_end,
        "attendants": int(attendants),
        "priority_tasks": [line for line in tasks.splitlines() if line.strip()],
        "notes": notes,
    }
    try:
        with st.spinner("Searching Oakridge policies and drafting the task sheet..."):
            result = ts.generate_task_sheet(request)
    except ts.ConfigError as exc:
        st.error(f"Setup error: {exc}")
        st.stop()

    if result.status == "drafted":
        st.warning("DRAFT ONLY. A wellness director or shift supervisor must review, correct and "
                   "approve this sheet before any attendant uses it.")
        if result.warnings:
            st.error("Automated checks found issues. See the end of the sheet.")
    elif result.status == "blocked":
        st.error("Blocked by the input guardrail. No model call was made.")
    else:
        st.error("No task sheet was drafted.")
    st.markdown(result.output)
    st.caption(f"Status: {result.status} | model calls: {result.model_calls} | tokens in/out: "
               f"{result.input_tokens}/{result.output_tokens} | seconds: {result.seconds:.2f} | "
               f"sources: {', '.join(result.sources) or 'none'} | logged to capstone/runs/log.jsonl")
    st.download_button("Download draft (.md)", result.output,
                       file_name=f"task-sheet-draft-{request['date']}-{shift.lower()}.md",
                       mime="text/markdown")
