"""CHECKPOINT 6: saved jobs and analytics, proved against the answer key.

It makes a job from the BankDemo check pack, runs it, and then looks at what the
Jobs page and the Analytics page show about that run.

 1. a job file is made from the check pack and read back without problems
 2. the job runs on its own connection: 15 checks fail, 444 failing rows, status fail, exit code 1
 3. the run is saved in the checked database, once per check, with no national id in clear text
 4. a job that cannot run (its connection is missing) stops with a plain message instead of a half-done run
 5. the Jobs page lists the job with its latest status FAIL, and shows 15 failed checks
 6. the Analytics page scores every table from the saved run, the same as from the run itself
 7. every table that has a planted defect scores below 100, and the worst table comes first
 8. the scores can be downloaded as CSV

Usage: python -m scripts.checkpoint6
"""
import logging
import os
import sys

logging.disable(logging.CRITICAL)                 # Streamlit's "bare mode" warnings are noise here
from sqlalchemy import text
from streamlit.testing.v1 import AppTest

from scripts.verify_masking import inspect_place
from src.analytics.scores import from_check_results, overall, table_scores
from src.checks.definition import load_checks
from src.inspector.scan import scan
from src.jobs.definition import JobDef, load_jobs, save_job
from src.jobs.runner import JobError, open_connection, run_job
from src.jobs.status import latest_runs, run_status
from src.results.locations import build_store, parse_location

PACK = "src/checks/packs/bankdemo.yml"
JOB_NAME = "checkpoint6_bankdemo"


def drive():
    """The test runs this in place of app.py: it shows the page named in session state."""
    import streamlit as st
    from src.ui.pages import PAGES
    PAGES[st.session_state.get("_page", "connect")][1]()


def fresh(page, state=None):
    at = AppTest.from_function(drive, default_timeout=300)
    at.session_state["_page"] = page
    for key, value in (state or {}).items():
        at.session_state[key] = value
    return at.run()


def frame_with(at, column):
    found = [d.value for d in at.dataframe if column in d.value.columns]
    return found[0] if found else None


def run(preset=None, pack=PACK, jobs_folder="jobs") -> bool:
    """preset: (engine, writer_engine, database name) for the offline self-test. In real use it is None
    and the job connects with the demo settings, like a real run."""
    done = []

    def check(label, ok, detail=""):
        done.append(bool(ok))
        print(f"{'ok  ' if ok else 'FAIL'} {label}" + (f"\n       {detail}" if detail and not ok else ""))

    # ---- 1. the job file
    job = JobDef(JOB_NAME, load_checks(pack), "made by checkpoint 6", "demo", ["checked"])
    path = save_job(job, jobs_folder)
    jobs, problems = load_jobs(jobs_folder)
    mine = [j for j in jobs if j.name == JOB_NAME]
    check(f"the job file {path} is written and read back ({len(mine[0].checks) if mine else 0} checks)",
          len(mine) == 1 and len(mine[0].checks) == len(job.checks) and not problems, str(problems))
    check("the file holds no password or connection URL", "password" not in open(path).read().lower()
          and "://" not in open(path).read())

    # ---- 2. run it
    if preset is None:
        engine, writer, database = open_connection(job)
    else:
        engine, writer, database = preset
    with engine.connect() as conn:
        planted = dict(conn.execute(text("SELECT check_name, expected_count FROM lab.answer_key")).all())
        ids = {r[0] for r in conn.execute(text("SELECT national_id FROM core.customer WHERE national_id IS NOT NULL"))}
    outcome = None
    try:
        outcome = run_job(job, engine=engine, writer_engine=writer, database_name=database)
    except JobError as exc:
        check("the job runs", False, str(exc))
    if outcome is not None:
        s = outcome.summary
        check(f"the job found {len(planted)} failing checks and {sum(planted.values())} failing rows",
              (s["fail"], s["failed_rows"]) == (len(planted), sum(planted.values())), str(s))
        check("no check ended in an error", s["error"] == 0)
        check("the status is fail and the exit code is 1", outcome.status == "fail" and outcome.exit_code == 1)
        check("the run was saved in the checked database", outcome.saved.get("checked") == "", str(outcome.saved))

        # ---- 3. what was saved
        store = build_store(parse_location("checked"), checked_engine=writer if writer is not None else engine)
        stored = store.get_results(outcome.run.run_id)
        check(f"every result was stored ({len(stored)} of {len(outcome.results)})", len(stored) == len(outcome.results))
        saved_run = store.get_run(outcome.run.run_id)
        check("the saved run carries the job's name", saved_run is not None and saved_run["pack_name"] == JOB_NAME)
        info = inspect_place(store, ids)
        check("no national id is stored in clear text", info.get("leaked", 1) == 0, f"{info.get('leaked')} cells")
        newest = latest_runs({"checked": store}).get(JOB_NAME)
        check("the newest run of the job is found, with status FAIL", newest is not None and run_status(newest) == "FAIL")

    # ---- 4. a job that cannot run
    broken = JobDef("checkpoint6_broken", load_checks(pack), "", "env:CHECKPOINT6_NOT_SET_ANYWHERE", ["local"])
    try:
        run_job(broken)
        stopped = False
    except JobError as exc:
        stopped = "CHECKPOINT6_NOT_SET_ANYWHERE" in str(exc)
    check("a job whose connection is missing stops with a plain message", stopped)

    if outcome is None:
        print(f"\n{sum(done)} of {len(done)} passed\nCHECKPOINT 6 FAILED")
        return False

    # ---- 5. the Jobs page
    session = {"engine": engine, "meta": scan(engine, database), "label": f"reader@{database}"}
    at = fresh("jobs", session)
    listed = frame_with(at, "job")
    row = listed[listed["job"] == JOB_NAME] if listed is not None else None
    check("the Jobs page lists the job with status FAIL and its 15 failed checks",
          row is not None and len(row) == 1 and list(row["status"]) == ["FAIL"] and list(row["failed checks"]) == [len(planted)],
          str(listed))
    check("the Jobs page did not crash", not at.exception)

    # ---- 6. the Analytics page, on the saved run
    expected = overall(from_check_results(outcome.results))
    lines = table_scores(from_check_results(outcome.results))
    at = fresh("analytics", session)
    metrics = {m.label: m.value for m in at.metric}
    check(f"the Analytics page shows the overall score ({expected['score']}) of the saved run",
          not at.exception and metrics.get("Overall score") == f"{expected['score']:.1f}", str(metrics))
    shown = frame_with(at, "score")
    check(f"it lists all {len(lines)} tables, the worst first",
          shown is not None and list(shown["table"]) == [l["table"] for l in lines] and list(shown["score"]) == [l["score"] for l in lines])

    # ---- 7. the scores make sense against the answer key
    defect_tables = {c.table for c in load_checks(pack) if c.id in planted}
    scores = {l["table"]: l["score"] for l in lines}
    low = [t for t in defect_tables if scores.get(t) is None or scores[t] >= 100]
    check(f"every table with a planted defect scores below 100 ({len(defect_tables)} tables)", not low, ", ".join(low))
    check("the worst table is first", [l["score"] for l in lines] == sorted(l["score"] for l in lines if l["score"] is not None)
          + [None] * sum(l["score"] is None for l in lines))
    check("the failing rows add up to the planted total", expected["failing rows"] == sum(planted.values()))

    # ---- 8. download
    check("the scores can be downloaded as CSV", len(at.get("download_button")) == 1)

    ok = all(done)
    print(f"\n{sum(done)} of {len(done)} passed")
    print("CHECKPOINT 6 PASSED" if ok else "CHECKPOINT 6 FAILED")
    if ok:
        print("\nStart the web page with:  docker compose exec app bash scripts/run_ui.sh   then open http://localhost:8501")
    return ok


if __name__ == "__main__":
    sys.exit(0 if run() else 1)
