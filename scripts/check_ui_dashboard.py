"""Self-test for page 7 (Dashboard). The page runs the way a browser would run it, against a small SQLite
database with saved runs, so it needs no database server and no browser.

Usage: python -m scripts.check_ui_dashboard
"""
import logging
import os
from dataclasses import replace
from datetime import datetime

logging.disable(logging.CRITICAL)                # Streamlit's "bare mode" warnings are noise in a test
from sqlalchemy import create_engine
from streamlit.testing.v1 import AppTest

from scripts.seed_demo_history import DEMO_JOB, build_demo_runs
from src.analytics.history import change, keep_failing, load_history, run_trend
from src.checks.definition import load_checks
from src.checks.runner import run_checks
from src.checks.sample_db import make_minibank
from src.inspector.scan import scan
from src.results.store import ResultStore, RunInfo

os.environ.pop("OPS_DSN", None)
results = []


def check(label, ok):
    results.append((label, bool(ok)))


def drive():
    import streamlit as st
    from src.ui.pages import PAGES
    PAGES["dashboard"][1]()


def fresh(**state):
    at = AppTest.from_function(drive, default_timeout=120)
    for key, value in state.items():
        at.session_state[key] = value
    return at.run()


def texts(at):
    parts = [e.value for e in at.markdown] + [e.value for e in at.error] + [e.value for e in at.success] \
        + [e.value for e in at.info] + [e.value for e in at.warning] + [e.value for e in at.caption] \
        + [e.value for e in at.title] + [e.value for e in at.subheader]
    return " | ".join(str(p) for p in parts)


def metric(at, label):
    found = [m for m in at.metric if m.label == label]
    return found[0] if found else None


def box(items, label):
    found = [w for w in items if w.label == label]
    assert found, f"no widget called '{label}' (found: {[w.label for w in items]})"
    return found[0]


def database_with_dq():
    engine = make_minibank()
    raw = engine.raw_connection()
    raw.execute("ATTACH DATABASE ':memory:' AS dq")
    raw.commit()
    raw.close()
    return engine


source = make_minibank()
meta = scan(source, "minibank")
real = run_checks(source, load_checks("src/checks/packs/bankdemo.yml"), meta)

# ---- no scan, nothing saved, no dq schema
at = fresh()
check("without a scan the page sends you to page 1", not at.exception and "Connect to a database first" in texts(at))

empty = database_with_dq()
ResultStore(empty, schema="dq").create()
at = fresh(engine=empty, meta=meta)
check("nothing saved: a plain message that names the demo history script",
      not at.exception and "Nothing has been saved" in texts(at) and "seed_demo_history" in texts(at) and not at.metric)

at = fresh(engine=make_minibank(), meta=meta)               # no dq schema at all
check("a database without the dq tables is explained like an empty one, not as a crash",
      not at.exception and "Nothing has been saved" in texts(at))

# ---- one saved run: no trend yet
checked = database_with_dq()
store = ResultStore(checked, schema="dq")
store.create()
store.save(RunInfo(database_name="minibank", dialect="sqlite", pack_name="nightly", started_at=datetime(2026, 6, 1, 3, 0, 0)), real)
at = fresh(engine=checked, meta=meta)
check("one saved run: the numbers are shown and the page says a trend needs two runs",
      not at.exception and metric(at, "Runs shown").value == "1" and "needs at least two saved runs" in texts(at))
check("one saved run: no 'since the run before' change is shown", not metric(at, "Quality score").delta)

# ---- the demo history on top
now = datetime(2026, 6, 15, 8, 0, 0)
for run, copy in build_demo_runs(real, now, "minibank", "sqlite"):
    store.save(run, copy)
history = load_history(store, DEMO_JOB, 20)
trend = run_trend(history)
at = fresh(engine=checked, meta=meta)
check("the job with the newest run is shown first", not at.exception and box(at.selectbox, "Job").value == DEMO_JOB)
check("the job list holds both jobs", set(box(at.selectbox, "Job").options) == {DEMO_JOB, "nightly"})
check("the quality score tile shows the score of the newest run", metric(at, "Quality score").value == f"{trend[-1]['score']:.1f}")
check("the score tile shows the change since the run before",
      metric(at, "Quality score").delta == f"{change(trend, 'score'):+.1f} since the run before")
check("the failing rows tile shows the newest run and how it moved",
      metric(at, "Failing rows").value == f"{trend[-1]['failing rows']:,}" and metric(at, "Failing rows").delta == f"{change(trend, 'failing rows'):+,.0f}")
check("the failed checks tile and the runs tile agree with the history",
      metric(at, "Failed checks").value == str(trend[-1]["checks failed"]) and metric(at, "Runs shown").value == "8")
check("one tile per severity, error first", [m.label for m in at.metric][-3:] == ["error checks failed", "warning checks failed", "info checks failed"])
check("five charts: score, failing rows, table scores, tables over time, failing rows per table", len(at.get("vega_lite_chart")) == 5)
check("a button downloads the trend as CSV", any(b.label == "Download the trend as CSV" for b in at.get("download_button")))
frames = [d.value for d in at.dataframe if "moving" in d.value.columns]
expected = keep_failing(history)
check("the table of failing checks has one line for each check that ever failed",
      len(frames) == 1 and len(frames[0]) == len(expected) and list(frames[0].columns) ==
      ["check", "table", "severity", "failed in", "rows now", "rows before", "moving"])
check("the table says which checks are fixed and which have fewer rows", {"fixed"} <= set(frames[0]["moving"]) and "worse" not in set(frames[0]["moving"]))
check("'failed in' is written as 'X of Y runs'", all(" of " in v and v.endswith(" runs") for v in frames[0]["failed in"]))

# ---- the controls
at = box(at.number_input, "Latest runs").set_value(3).run()
check("'Latest runs' limits the history to the newest runs", not at.exception and metric(at, "Runs shown").value == "3")
at = box(at.selectbox, "Job").select("nightly").run()
check("choosing another job shows that job's runs only",
      not at.exception and metric(at, "Runs shown").value == "1" and "needs at least two saved runs" in texts(at))
at = fresh(engine=checked, meta=meta)
at = box(at.multiselect, "Tables").set_value([]).run()
check("no table chosen for the trend: a plain message", not at.exception and "Choose at least one table" in texts(at))

# ---- everything passes
clean = database_with_dq()
clean_store = ResultStore(clean, schema="dq")
clean_store.create()
passing = [replace(r, status="pass", failed_rows=0, failed_pct=0.0, sample_rows=[], sample_columns=[]) if r.status == "fail" else r for r in real]
clean_store.save(RunInfo(database_name="minibank", dialect="sqlite", pack_name="clean", started_at=datetime(2026, 6, 2, 3, 0, 0)), passing)
at = fresh(engine=clean, meta=meta)
check("when nothing fails the page says so, and the score is 100",
      not at.exception and "No check failed in the latest run" in texts(at) and metric(at, "Quality score").value == "100.0")

for label, ok in results:
    print(f"{'ok  ' if ok else 'FAIL'} {label}")
print(f"\n{sum(ok for _, ok in results)} of {len(results)} passed")
raise SystemExit(0 if all(ok for _, ok in results) else 1)
