"""What the pages share while one browser tab is open.

Streamlit re-runs a page from the top every time you click something. Anything
that must survive a click lives in st.session_state, and its names are written
down here once so a typo cannot silently create a second variable.

    engine         the read-only engine of the database being checked
    writer_engine  optional engine of a login that may write to the dq schema
    label          the connection in words (never holds the password)
    meta           what the scan found (DatabaseMeta)
    suggestions    suggested checks for this scan
    ticked         {check id: True/False} for the suggestions
    manual         checks built by hand
    results        the CheckResult list of the last run
    ran_checks     the checks that produced those results
    run_info       the RunInfo of the last run
    wh_target      the warehouse that is connected (page 8); it stays when the source changes
    wh_plan        the preview of a move: what is clean and what is rejected
    wh_result      the result of the last move, with the proof checks on the warehouse
"""
from __future__ import annotations

import streamlit as st

WORK_KEYS = ("suggestions", "ticked", "manual", "results", "ran_checks", "run_info", "excel", "ticks_version",
             "wh_plan", "wh_result")


def get(key: str, default=None):
    return st.session_state.get(key, default)


def put(**values) -> None:
    st.session_state.update(values)


def reset_work() -> None:
    """A new connection starts a new piece of work: forget everything derived from the old one."""
    for key in WORK_KEYS:
        st.session_state.pop(key, None)


def need_scan() -> bool:
    """Show a hint and return True when there is no scan yet (a page then stops)."""
    if get("meta") is None:
        st.info("Connect to a database first: open page **1. Connect and scan** in the sidebar.")
        return True
    return False
