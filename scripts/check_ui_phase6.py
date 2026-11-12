"""Self-test for page 5 (Jobs) and page 6 (Analytics). Each page runs the way a browser would run it,
against small SQLite databases, so it needs no SQL Server and no browser.

Usage: python -m scripts.check_ui_phase6
"""
import logging
import os
import tempfile

logging.disable(logging.CRITICAL)                # Streamlit's "bare mode" warnings are noise in a test
import sqlite3
import sys

from streamlit.testing.v1 import AppTest

from src.analytics.scores import overall, table_scores, from_check_results
from src.checks.definition import CheckDef, load_checks
from src.checks.runner import run_checks
from src.checks.sample_db import make_minibank
from src.inspector.scan import scan
from src.jobs.definition import load_job
from src.results.store import ResultStore, RunInfo

ROOT = os.getcwd()
sys.path.insert(0, ROOT)
os.environ.pop("OPS_DSN", None)
for name in ("MSSQL_HOST", "MSSQL_DB", "MSSQL_READER_USER", "MSSQL_READER_PASSWORD"):
    os.environ.pop(name, None)

results = []


def check(label, ok, detail=""):
    results.append((label, bool(ok), detail))


def drive():
    import streamlit as st
    from src.ui.pages import PAGES
    PAGES[st.session_state.get("_page", "connect")][1]()


def fresh(page, **state):
    at = AppTest.from_function(drive, default_timeout=120)
    at.session_state["_page"] = page
    for key, value in state.items():
        at.session_state[key] = value
    return at.run()


def press(at, label):
    button = [b for b in at.button if b.label == label]
    assert button, f"no button called '{label}' (found: {[b.label for b in at.button]})"
    return button[0].click().run()


def widget(items, label):
    found = [w for w in items if w.label.startswith(label)]
    assert found, f"no widget called '{label}' (found: {[w.label for w in items]})"
    return found[0]


def texts(at):
    parts = [e.value for e in at.markdown] + [e.value for e in at.error] + [e.value for e in at.success] \
        + [e.value for e in at.info] + [e.value for e in at.warning] + [e.value for e in at.caption] \
        + [e.value for e in at.title] + [e.value for e in at.subheader]
    return " | ".join(str(p) for p in parts)


def no_crash(at):
    return not at.exception


def frame_with(at, column):
    found = [d.value for d in at.dataframe if column in d.value.columns]
    return found[0] if found else None


def metric(at, label):
    return [m.value for m in at.metric if m.label == label][0]


with tempfile.TemporaryDirectory() as folder:
    here = os.getcwd()
    os.chdir(folder)
    try:
        # a tiny source database with one empty name, and a place to save results
        with sqlite3.connect("source.db") as db:
            db.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, name TEXT)")
            db.executemany("INSERT INTO t VALUES (?, ?)", [(1, "a"), (2, None), (3, "c")])
        os.environ["TEST_SRC_URL"] = f"sqlite:///{folder}/source.db"
        os.environ["TEST_RES_URL"] = f"sqlite:///{folder}/results.db"
        mine = CheckDef("t_name_not_null", "not_null", "main.t", ["name"], severity="error", description="name must be filled in")
        chosen = dict(suggestions=[], ticked={}, manual=[mine])

        # ---- page 5: Jobs
        at = fresh("jobs")
        check("page 5 opens without an error", no_crash(at) and "5. Jobs" in texts(at))
        check("without a selection it says how to make a job", "choose checks on page 2" in texts(at))
        check("with no jobs it says so", "No jobs yet" in texts(at))

        at = fresh("jobs", **chosen)
        check("page 5 says how many checks will go into the job", no_crash(at) and "1 checks" in texts(at))
        at = press(at, "Save job")
        check("an empty name is refused with a reason", "job name" in texts(at) and not os.path.exists("jobs"))
        widget(at.text_input, "Job name").set_value("mini_job")
        widget(at.radio, "Which database").set_value("A connection URL kept in an environment variable")
        at = at.run()
        at = press(at, "Save job")
        check("an environment connection without a variable name is refused", "connection" in texts(at) and not os.path.exists("jobs/mini_job.yml"))
        widget(at.text_input, "Environment variable that holds the connection").set_value("TEST_SRC_URL")
        widget(at.multiselect, "Where to save").set_value([])
        widget(at.text_input, "Another place").set_value("TEST_RES_URL")
        at = at.run()
        at = press(at, "Save job")
        check("a valid job is saved", no_crash(at) and "Saved jobs/mini_job.yml" in texts(at) and os.path.exists("jobs/mini_job.yml"))
        job = load_job("jobs/mini_job.yml")
        check("the file holds the checks, the connection name and the place, but no URL",
              [c.id for c in job.checks] == ["t_name_not_null"] and job.connection == "env:TEST_SRC_URL"
              and job.results == ["env:TEST_RES_URL"] and "sqlite" not in open("jobs/mini_job.yml").read())
        at = press(at, "Save job")
        check("saving the same name again needs 'Replace'", "already exists" in texts(at))
        widget(at.checkbox, "Replace the job").check()
        at = at.run()
        at = press(at, "Save job")
        check("with 'Replace' ticked the job is saved again", "Saved jobs/mini_job.yml" in texts(at) and not at.error)

        at = fresh("jobs", **chosen)
        listed = frame_with(at, "job")
        check("the list shows the job, never run", listed is not None and list(listed["job"]) == ["mini_job"] and list(listed["status"]) == ["NEVER RUN"])
        at = press(at, "Run now")
        outcome = at.session_state["job_outcome"]
        check("Run now runs the job on its own connection and finds the empty name",
              no_crash(at) and outcome.status == "fail" and outcome.summary["failed_rows"] == 1)
        check("the page says it failed and where it saved", "some checks failed" in texts(at) and "Saved to env:TEST_RES_URL: yes" in texts(at))
        check("the failing check is listed", frame_with(at, "check") is not None and "t_name_not_null" in list(frame_with(at, "check")["check"]))
        check("the result was really saved", len(ResultStore(__import__("sqlalchemy").create_engine(os.environ["TEST_RES_URL"])).list_runs()) == 1)

        at = fresh("jobs", **chosen)
        listed = frame_with(at, "job")
        check("a new visit shows the job's last status, found in the results place",
              list(listed["status"]) == ["FAIL"] and list(listed["failed checks"]) == [1] and list(listed["found in"]) == ["env:TEST_RES_URL"])

        saved_url = os.environ.pop("TEST_SRC_URL")
        at = fresh("jobs", **chosen)
        at = press(at, "Run now")
        check("a job that cannot run explains why instead of crashing", no_crash(at) and "could not run" in texts(at) and "TEST_SRC_URL" in texts(at))
        os.environ["TEST_SRC_URL"] = saved_url

        open("jobs/bad.yml", "w").write("job: bad\nchecks: []\n")
        at = fresh("jobs")
        check("a broken job file is reported and skipped", no_crash(at) and "bad.yml" in texts(at) and "no checks" in texts(at)
              and list(frame_with(at, "job")["job"]) == ["mini_job"])

        # ---- page 6: Analytics
        at = fresh("analytics")
        check("page 6 without a scan sends you to page 1", no_crash(at) and "Connect to a database first" in texts(at))

        engine = make_minibank()
        raw = engine.raw_connection()
        raw.execute("ATTACH DATABASE ':memory:' AS dq")
        raw.commit()
        raw.close()
        meta = scan(engine, "mini", profile=True)
        ran = run_checks(engine, load_checks(os.path.join(ROOT, "src/checks/packs/bankdemo.yml")), scan(engine, "mini"))
        expected_lines = table_scores(from_check_results(ran))
        expected_top = overall(from_check_results(ran))
        connected = dict(engine=engine, meta=meta, label="reader@minibank")

        at = fresh("analytics", **connected)
        check("without a run on page 3 the saved runs are offered", no_crash(at) and "Nothing has been saved" in texts(at))

        at = fresh("analytics", results=ran, run_info=RunInfo("mini", "sqlite", "web_ui"), **connected)
        check("page 6 scores the run of page 3", no_crash(at) and "Scoring the run on page 3" in texts(at))
        check("it shows the overall score and the number of tables",
              float(metric(at, "Overall score")) == expected_top["score"] and metric(at, "Tables scored") == str(expected_top["tables"]))
        check("it counts the tables rated Poor", metric(at, "Tables rated Poor") == str(expected_top["by rating"]["Poor"]))
        scores = frame_with(at, "score")
        check("the table lists every table with its score, worst first",
              scores is not None and list(scores["table"]) == [l["table"] for l in expected_lines]
              and list(scores["score"])[0] == expected_lines[0]["score"])
        detail = frame_with(at, "weight")
        check("the checks of the worst table are listed below", detail is not None and "FAIL" in list(detail["status"]))
        widget(at.selectbox, "Table").select(expected_lines[-1]["table"])
        at = at.run()
        check("choosing another table shows its checks", no_crash(at) and len(frame_with(at, "weight")) == len([r for r in ran if (r.table or "(no table: custom SQL)") == expected_lines[-1]["table"]]))
        widget(at.multiselect, "Show tables rated").set_value(["Poor"])
        at = at.run()
        check("the rating filter keeps only the chosen ratings", set(frame_with(at, "score")["rating"]) == {"Poor"})
        check("a CSV of the scores can be downloaded", len(at.get("download_button")) == 1)

        store = ResultStore(engine, schema="dq")
        store.create()
        saved_run = RunInfo("mini", "sqlite", "bankdemo_daily")
        store.save(saved_run, ran)
        at = fresh("analytics", **connected)
        check("a saved run is listed and scored", no_crash(at) and "Scoring" in texts(at) and "bankdemo_daily" in texts(at))
        check("a saved run gets the same scores as the run that made it",
              float(metric(at, "Overall score")) == expected_top["score"] and list(frame_with(at, "score")["table"]) == [l["table"] for l in expected_lines])
        check("the job filter lists the job names", "bankdemo_daily" in widget(at.selectbox, "Job").options)

        at = fresh("analytics", results=ran, run_info=saved_run, **connected)
        widget(at.radio, "Score").set_value("A saved run")
        at = at.run()
        check("the choice between the current run and a saved run works", no_crash(at) and "Scoring" in texts(at) and "page 3" not in texts(at).split("Scoring")[1][:40])
    finally:
        os.chdir(here)

print()
for label, ok, detail in results:
    print(f"{'ok  ' if ok else 'FAIL'} {label}" + (f"\n       {detail}" if detail and not ok else ""))
print(f"\n{sum(ok for _, ok, _ in results)} of {len(results)} passed")
raise SystemExit(0 if all(ok for _, ok, _ in results) else 1)
