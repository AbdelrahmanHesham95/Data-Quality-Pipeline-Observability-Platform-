"""Page 7: the dashboard. Quality score per table, failing checks and bad rows, and how they move over time.

It reads the runs that were saved (page 4, a job on page 5, or the demo history) and shows ONE job at a time,
because a trend only means something when the same checks ran each time. It never runs a check itself.
"""
from __future__ import annotations

import os

import altair as alt
import pandas as pd
import streamlit as st

from src.analytics.history import (SEVERITIES, change, failing_by_table, jobs_with_runs, keep_failing, latest_table_scores,
                                   load_history, run_trend, severity_totals, table_trend)
from src.analytics.scores import GOOD_FROM, WATCH_FROM
from src.jobs.status import stores_for_reading
from src.results.csv_export import rows_to_csv
from src.ui import state

RATING_COLORS = {"Good": "#2e8b57", "Watch": "#e0a100", "Poor": "#c0392b", "No checks": "#9aa0a6"}
SEVERITY_COLORS = {"error": "#b3261e", "warning": "#e8a317", "info": "#3b6fb6"}
MOVING_TEXT = {"new": "new", "more rows": "worse", "fewer rows": "better", "same": "same", "fixed": "fixed",
               "not in the latest run": "not in the latest run"}


def render() -> None:
    st.title("7. Dashboard")
    if state.need_scan():
        return
    st.write("How good the data is, which checks keep failing, and whether it is getting better. "
             "The dashboard reads the runs you **saved** (page 4, a job on page 5 or the demo history) "
             "and shows one job at a time.")
    history, job = _pick_history()
    if history is None:
        return
    _numbers(history, job)
    _trend(history)
    _tables(history)
    _failing(history)


# ---- which runs? ---------------------------------------------------------------------------

def _pick_history() -> tuple[list[dict] | None, str]:
    places = [("Inside the checked database (schema dq)", "checked")]
    if os.environ.get("OPS_DSN"):
        places.append(("This tool's own Postgres (schema dq)", "local"))
    left, middle, right = st.columns([2, 2, 1])
    place = left.selectbox("Look in", [p[0] for p in places])
    stores, problems = stores_for_reading([dict(places)[place]], checked_engine=state.get("engine"))
    for text in problems:
        st.warning(text)
    if not stores:
        return None, ""
    store = next(iter(stores.values()))
    try:
        jobs = jobs_with_runs(store)
    except Exception:
        jobs = []
    if not jobs:
        st.info("Nothing has been saved there yet. Run checks on page 3 and save them on page 4, run a job on page 5, "
                "or fill it with the demo history: `python -m scripts.seed_demo_history`.")
        return None, ""
    job = middle.selectbox("Job", jobs, help="A trend compares runs of the same checks, so one job at a time.")
    limit = right.number_input("Latest runs", min_value=2, max_value=50, value=20, step=1)
    history = load_history(store, job, int(limit))
    if not history:
        st.info("This job has no saved runs.")
        return None, ""
    return history, job


# ---- the numbers at the top ---------------------------------------------------------------

def _numbers(history: list[dict], job: str) -> None:
    trend = run_trend(history)
    now = trend[-1]
    st.caption(f"Job **{job}**: {len(history)} saved run(s), the latest from {now['started_at']} UTC.")
    a, b, c, d, e = st.columns(5)
    delta = change(trend, "score")
    a.metric("Quality score", "-" if now["score"] is None else f"{now['score']:.1f}",
             None if delta is None else f"{delta:+.1f} since the run before")
    rows_delta = change(trend, "failing rows")
    b.metric("Failing rows", f"{now['failing rows']:,}",
             None if rows_delta is None else f"{rows_delta:+,.0f}", delta_color="inverse")
    failed_delta = change(trend, "checks failed")
    c.metric("Failed checks", now["checks failed"], None if failed_delta is None else f"{failed_delta:+.0f}",
             delta_color="inverse")
    d.metric("Tables rated Poor", now["tables Poor"], f"of {now['tables']}", delta_color="off")
    e.metric("Runs shown", len(history))
    if now["could not run"]:
        st.warning(f"{now['could not run']} check(s) of the latest run could not run and are not counted.")


# ---- over time ----------------------------------------------------------------------------

def _trend(history: list[dict]) -> None:
    st.subheader("Over time")
    trend = run_trend(history)
    if len(trend) < 2:
        st.info("A trend needs at least two saved runs. Save another run (page 4 or a job on page 5), "
                "or use the demo history: `python -m scripts.seed_demo_history`.")
    frame = pd.DataFrame(trend)
    frame["started_at"] = pd.to_datetime(frame["started_at"])
    left, right = st.columns(2)
    with left:
        st.caption("Quality score of each run (the dashed lines are Good from %d and Watch from %d)" % (GOOD_FROM, WATCH_FROM))
        scored = frame.dropna(subset=["score"])
        line = alt.Chart(scored).mark_line(point=True, color="#3b6fb6").encode(
            x=alt.X("started_at:T", title=None),
            y=alt.Y("score:Q", scale=alt.Scale(domain=[0, 100]), title="score"),
            tooltip=[alt.Tooltip("started_at:T", title="run"), alt.Tooltip("score:Q"), "failing rows", "checks failed"])
        bands = alt.Chart(pd.DataFrame({"y": [GOOD_FROM, WATCH_FROM]})).mark_rule(strokeDash=[4, 4], color="#9aa0a6").encode(y="y:Q")
        st.altair_chart(line + bands, use_container_width=True)
    with right:
        st.caption("Failing rows of each run (a row that breaks two checks is counted twice)")
        bars = alt.Chart(frame).mark_bar(color="#c0392b").encode(
            x=alt.X("started_at:T", title=None), y=alt.Y("failing rows:Q", title="failing rows"),
            tooltip=[alt.Tooltip("started_at:T", title="run"), "failing rows", "checks failed"])
        st.altair_chart(bars, use_container_width=True)
    columns = ["started_at", "score", "failing rows", "checks failed", "checks passed", "could not run", "tables Poor"]
    st.download_button("Download the trend as CSV", rows_to_csv(columns, [[str(t[c]) if c == "started_at" else t[c] for c in columns] for t in trend]),
                       file_name="quality_trend.csv", mime="text/csv")


# ---- the tables ---------------------------------------------------------------------------

def _tables(history: list[dict]) -> None:
    st.subheader("Tables")
    lines = [l for l in latest_table_scores(history) if l["score"] is not None]
    if not lines:
        st.info("No table has a score yet.")
        return
    st.caption("Score of every table in the latest run, the worst first")
    frame = pd.DataFrame(lines)
    chart = alt.Chart(frame).mark_bar().encode(
        y=alt.Y("table:N", sort=[l["table"] for l in lines], title=None),
        x=alt.X("score:Q", scale=alt.Scale(domain=[0, 100])),
        color=alt.Color("rating:N", scale=alt.Scale(domain=list(RATING_COLORS), range=list(RATING_COLORS.values())), legend=alt.Legend(title=None)),
        tooltip=["table", "score", "rating", "failed", "failing rows", "biggest problem"])
    st.altair_chart(chart.properties(height=max(120, 34 * len(lines))), use_container_width=True)
    if len(history) < 2:
        return
    st.caption("Score of the tables over time")
    worst = [l["table"] for l in lines[:3]]
    chosen = st.multiselect("Tables", [l["table"] for l in lines], default=worst)
    points = table_trend(history, chosen)
    if not points:
        st.info("Choose at least one table.")
        return
    data = pd.DataFrame(points)
    data["started_at"] = pd.to_datetime(data["started_at"])
    st.altair_chart(alt.Chart(data).mark_line(point=True).encode(
        x=alt.X("started_at:T", title=None), y=alt.Y("score:Q", scale=alt.Scale(domain=[0, 100])), color=alt.Color("table:N", legend=alt.Legend(title=None)),
        tooltip=[alt.Tooltip("started_at:T", title="run"), "table", "score"]), use_container_width=True)


# ---- the failing checks -------------------------------------------------------------------

def _failing(history: list[dict]) -> None:
    st.subheader("Failing checks and bad rows")
    rows = history[-1]["rows"]
    by_severity = severity_totals(rows)
    cols = st.columns(len(SEVERITIES))
    for col, line in zip(cols, by_severity):
        col.metric(f"{line['severity']} checks failed", line["failed checks"], f"{line['failing rows']:,} failing rows", delta_color="off")
    by_table = failing_by_table(rows)
    if not by_table:
        st.success("No check failed in the latest run.")
    else:
        st.caption("Failing rows per table in the latest run, by the severity of the check")
        long = pd.DataFrame([{"table": l["table"], "severity": s, "failing rows": l[s]} for l in by_table for s in SEVERITIES])
        st.altair_chart(alt.Chart(long).mark_bar().encode(
            y=alt.Y("table:N", sort=[l["table"] for l in by_table], title=None), x=alt.X("failing rows:Q", title="failing rows"),
            color=alt.Color("severity:N", scale=alt.Scale(domain=list(SEVERITY_COLORS), range=list(SEVERITY_COLORS.values())), legend=alt.Legend(title=None)),
            tooltip=["table", "severity", "failing rows"]).properties(height=max(120, 34 * len(by_table))), use_container_width=True)
    st.caption("Every check that failed at least once in the runs shown")
    keep = keep_failing(history)
    if not keep:
        st.info("No check failed in these runs.")
        return
    table = [{"check": l["check"], "table": l["table"], "severity": l["severity"],
              "failed in": f"{l['failed']} of {l['ran']} runs", "rows now": l["latest rows"],
              "rows before": l["previous rows"], "moving": MOVING_TEXT[l["moving"]]} for l in keep]
    st.dataframe(table, hide_index=True)
    st.caption("moving: **new** failed for the first time, **worse** more failing rows than the run before, **better** fewer, "
               "**same**, **fixed** failed before and passes now.")
