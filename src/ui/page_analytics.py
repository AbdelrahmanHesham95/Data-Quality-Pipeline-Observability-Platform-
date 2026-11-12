"""Page 6: a quality score for every table, from one run (the one on page 3, or a saved one)."""
from __future__ import annotations

import os

import pandas as pd
import streamlit as st

from src.analytics.scores import RATINGS, checks_of_table, from_check_results, overall, table_scores
from src.jobs.status import stores_for_reading
from src.results.csv_export import rows_to_csv
from src.ui import state

CURRENT = "The run on page 3 (not saved)"
SAVED = "A saved run"
COLORS = {"Good": "#d6f0d6", "Watch": "#fff0c2", "Poor": "#f6cfd2"}


def render() -> None:
    st.title("6. Analytics")
    if state.need_scan():
        return
    st.write("Every table gets a **quality score** from 0 to 100: the share of its checks that passed, "
             "where a failed check weighs more when its severity is higher.")
    with st.expander("How exactly is the score worked out?"):
        st.write("Score = weight of the checks that passed / weight of all checks that ran x 100. "
                 "A check weighs 1 if its severity is **info**, 2 if **warning**, 3 if **error**. "
                 "A check that could not run or was switched off is not counted; it is listed separately "
                 "(a broken check says nothing about the data). **Good** is 95 or more, **Watch** is 80 up to 95, "
                 "**Poor** is below 80. Checks that name no table (custom SQL) are grouped on one line.")
    rows, label = _pick_run()
    if rows is None:
        return
    if not rows:
        st.info("This run has no results to score.")
        return
    _show(rows, label)


# ---- which run? ---------------------------------------------------------------------------

def _pick_run() -> tuple[list[dict] | None, str]:
    options = ([CURRENT] if state.get("results") is not None else []) + [SAVED]
    source = st.radio("Score", options, horizontal=True)
    if source == CURRENT:
        return from_check_results(state.get("results")), f"the run on page 3 ({len(state.get('results'))} checks)"

    places = [("Inside the checked database (schema dq)", "checked")]
    if os.environ.get("OPS_DSN"):
        places.append(("This tool's own Postgres (schema dq)", "local"))
    place = st.selectbox("Look in", [p[0] for p in places])
    spec = dict(places)[place]
    stores, problems = stores_for_reading([spec], checked_engine=state.get("engine"))
    for text in problems:
        st.warning(text)
    if not stores:
        return None, ""
    store = next(iter(stores.values()))
    try:
        runs = store.list_runs(50)
    except Exception:
        runs = []
    if not runs:
        st.info("Nothing has been saved there yet. Run checks on page 3 and save them on page 4, "
                "or run a job on page 5.")
        return None, ""
    names = sorted({r["pack_name"] or "(no name)" for r in runs})
    job = st.selectbox("Job", ["All"] + names)
    runs = [r for r in runs if job == "All" or (r["pack_name"] or "(no name)") == job]
    chosen = st.selectbox("Run", [r["run_id"] for r in runs], format_func=lambda i: _run_label(next(r for r in runs if r["run_id"] == i)))
    return store.get_results(chosen), _run_label(next(r for r in runs if r["run_id"] == chosen))


def _run_label(run: dict) -> str:
    return (f"{run['started_at']} UTC | {run['pack_name'] or 'no name'} | {run['checks_failed']} failed checks | "
            f"{run['failed_rows_total']:,} failing rows")


# ---- the scores ---------------------------------------------------------------------------

def _show(rows: list[dict], label: str) -> None:
    top = overall(rows)
    st.caption(f"Scoring {label}")
    a, b, c, d = st.columns(4)
    a.metric("Overall score", "-" if top["score"] is None else f"{top['score']:.1f}")
    b.metric("Tables scored", top["tables"])
    c.metric("Tables rated Poor", top["by rating"]["Poor"])
    d.metric("Failing rows", f"{top['failing rows']:,}")
    if top["could not run"]:
        st.warning(f"{top['could not run']} check(s) could not run and are not counted. "
                   "Their message is in the table of checks below.")

    show = st.multiselect("Show tables rated", list(RATINGS), default=list(RATINGS))
    lines = [l for l in table_scores(rows) if l["rating"] in show]
    if not lines:
        st.info("No table has this rating.")
        return
    frame = pd.DataFrame(lines)
    styled = frame.style.map(lambda v: f"background-color: {COLORS.get(v, 'transparent')}; color: #1a1a1a"
                             if v in COLORS else "", subset=["rating"])
    st.dataframe(styled, hide_index=True,
                 column_config={"score": st.column_config.ProgressColumn("score", min_value=0, max_value=100, format="%.1f"),
                                "worst failed %": st.column_config.NumberColumn("worst failed %", format="%.2f")})
    columns = list(lines[0])
    st.download_button("Download the scores as CSV", rows_to_csv(columns, [[l[c] for c in columns] for l in lines]),
                       file_name="table_scores.csv", mime="text/csv")

    st.subheader("The checks behind one table")
    pick = st.selectbox("Table", [l["table"] for l in lines])
    st.dataframe(checks_of_table(rows, pick), hide_index=True)
