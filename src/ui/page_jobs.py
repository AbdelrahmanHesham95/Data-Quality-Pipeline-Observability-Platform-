"""Page 5: saved jobs. Make one from the checks you chose, see how each one last went, run one now."""
from __future__ import annotations

import os
from pathlib import Path

import streamlit as st

from src.jobs.definition import JOBS_FOLDER, JobDef, load_jobs, save_job, validate_job
from src.jobs.runner import JobError, run_job
from src.jobs.status import latest_runs, run_status, stores_for_reading
from src.ui import state
from src.ui.logic import results_rows, selected_checks

DEMO = "The demo settings (BankDemo, from the .env file)"
OTHER = "A connection URL kept in an environment variable"


def render() -> None:
    st.title("5. Jobs")
    st.write("A **job** is a saved set of checks: which connection to use, which checks to run, and where to save "
             "the results. It is one small file in the `jobs/` folder (no passwords inside). Jobs run when you "
             "press the button below, or with `python -m scripts.run_job NAME`.")
    _make()
    st.divider()
    _list_and_run()


# ---- make a job -------------------------------------------------------------------------------

def _make() -> None:
    st.subheader("Make a job from your checks")
    suggestions = state.get("suggestions")
    if suggestions is None:
        st.info("To make a job from your own selection, connect on page 1 and choose checks on page 2. "
                "You can also make a job from a check-pack file: `python -m scripts.make_job NAME PACK.yml`.")
        return
    checks = selected_checks(suggestions, state.get("ticked"), state.get("manual"))
    if not checks:
        st.warning("No check is selected. Go to **2. Choose checks** first.")
        return
    st.write(f"The **{len(checks)} checks** you selected on page 2 will go into the job.")
    left, right = st.columns(2)
    name = left.text_input("Job name", placeholder="for example bankdemo_daily",
                           help="Lowercase letters, digits and underscores. It becomes the file name.")
    description = right.text_input("Description (optional)")
    connection = left.radio("Which database does the job check?", [DEMO, OTHER])
    variable = ""
    if connection == OTHER:
        variable = left.text_input("Environment variable that holds the connection URL", placeholder="MY_SOURCE_URL")
    places = right.multiselect("Where to save the results", ["checked", "local"], default=["checked"],
                               help="checked = the dq schema of the checked database; local = this tool's own Postgres")
    extra = right.text_input("Another place: environment variable that holds its URL (optional)", placeholder="MY_RESULTS_URL")
    tolerance = left.number_input("Failing rows tolerated for checks without their own limit (%)", min_value=0.0,
                                  max_value=100.0, value=0.0, step=0.5)
    replace = right.checkbox("Replace the job if one with this name exists")

    if st.button("Save job", type="primary"):
        job = JobDef(name.strip(), checks, description.strip(),
                     "demo" if connection == DEMO else f"env:{variable.strip()}",
                     places + ([f"env:{extra.strip()}"] if extra.strip() else []), float(tolerance))
        problems = validate_job(job)
        target = Path(JOBS_FOLDER) / f"{job.name}.yml"
        if not problems and target.exists() and not replace:
            problems.append(f"a job called '{job.name}' already exists; tick 'Replace the job' to overwrite it")
        if problems:
            for text in problems:
                st.error(text)
        else:
            path = save_job(job, JOBS_FOLDER)
            st.success(f"Saved {path} with {len(job.checks)} checks.")


# ---- the jobs, and running one ------------------------------------------------------------------

def _list_and_run() -> None:
    st.subheader("Your jobs")
    jobs, errors = load_jobs(JOBS_FOLDER)
    for file, problem in errors.items():
        st.warning(f"The file {file} has problems and is skipped:\n\n" + problem)
    if not jobs:
        st.info("No jobs yet. Make one above, or use `python -m scripts.make_job`.")
        return

    stores, problems = stores_for_reading([p for j in jobs for p in j.results if not p.startswith("env:") or os.environ.get(p[4:])],
                                          checked_engine=state.get("engine"))
    latest = latest_runs(stores)
    rows = []
    for j in jobs:
        run = latest.get(j.name)
        rows.append({"job": j.name, "status": run_status(run), "checks": len(j.checks),
                     "last run (UTC)": str(run["started_at"]) if run else "",
                     "failed checks": run["checks_failed"] if run else None,
                     "failing rows": run["failed_rows_total"] if run else None,
                     "found in": run["place"] if run else "", "saves to": ", ".join(j.results),
                     "switched off": "" if j.enabled else "yes", "description": j.description})
    st.dataframe(rows, hide_index=True)
    if problems and not stores:
        st.caption("Status needs a place to read from: connect on page 1, or set up the results place. "
                   + "; ".join(problems))

    st.subheader("Run a job now")
    runnable = [j.name for j in jobs if j.enabled]
    if not runnable:
        st.info("Every job is switched off (enabled: false in its file).")
        return
    pick = st.selectbox("Job", runnable)
    st.caption("A job uses its own connection (the demo settings or the environment variable named in its file), "
               "not the connection of page 1.")
    if st.button("Run now", type="primary"):
        _run(next(j for j in jobs if j.name == pick))
    outcome = state.get("job_outcome")
    if outcome is not None:
        _show_outcome(outcome)


def _run(job: JobDef) -> None:
    state.put(job_outcome=None)
    bar = st.progress(0.0, text="Starting...")

    def progress(done: int, total: int, result) -> None:
        bar.progress(done / total, text=f"Checked {done} of {total}: {result.check_id} ({result.status})")

    try:
        outcome = run_job(job, progress=progress)
    except JobError as exc:
        bar.empty()
        st.error(f"The job could not run: {exc}")
        return
    bar.progress(1.0, text=f"Finished {len(outcome.results)} checks.")
    state.put(job_outcome=outcome)


def _show_outcome(outcome) -> None:
    s = outcome.summary
    (st.success if outcome.status == "pass" else st.error)(
        f"Job '{outcome.job}': " + ("every check passed." if outcome.status == "pass" else "some checks failed."))
    a, b, c, d = st.columns(4)
    a.metric("Passed", s["pass"])
    b.metric("Failed", s["fail"])
    c.metric("Errors", s["error"])
    d.metric("Failing rows", f"{s['failed_rows']:,}")
    for place, problem in outcome.saved.items():
        (st.warning if problem else st.caption)(f"Saved to {place}: " + (f"NOT SAVED ({problem})" if problem else "yes"))
    st.dataframe([r for r in results_rows(outcome.results) if r["status"] != "PASS"], hide_index=True)
    st.info("Next: open **6. Analytics** and choose **A saved run** to see a quality score for every table.")
