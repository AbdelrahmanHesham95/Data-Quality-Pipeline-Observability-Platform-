"""Self-test for the dashboard numbers and the demo history. Needs no database server and no browser.

Usage: python -m scripts.check_history
"""
from datetime import datetime

from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from scripts.seed_demo_history import DEMO_JOB, FACTORS, build_demo_runs, remove_old_demo_runs
from src.analytics.history import (change, failing_by_table, job_of, jobs_with_runs, keep_failing, latest_table_scores,
                                   load_history, run_trend, severity_totals, table_trend)
from src.analytics.scores import from_check_results, overall
from src.checks.definition import load_checks
from src.checks.runner import run_checks, summarize
from src.checks.sample_db import make_minibank
from src.inspector.scan import scan
from src.results.store import ResultStore, RunInfo

results = []


def check(label, ok):
    results.append((label, bool(ok)))


def row(check_id, table, status, severity="warning", failed=0, total=100):
    return {"check_id": check_id, "check_type": "not_null", "table_name": table, "column_names": "c", "severity": severity,
            "status": status, "total_rows": total, "failed_rows": failed, "failed_pct": None, "error_message": ""}


def history_of(*runs):
    return [{"run": {"run_id": f"r{i}", "started_at": datetime(2026, 1, 1 + i)}, "rows": rows} for i, rows in enumerate(runs)]


# ---- 1. the numbers, on hand-made runs
first = [row("a", "core.t", "fail", "error", 10), row("b", "core.t", "pass"), row("c", "core.u", "fail", "info", 4),
         row("d", "core.u", "pass", "warning")]
second = [row("a", "core.t", "fail", "error", 6), row("b", "core.t", "pass"), row("c", "core.u", "pass", "info"),
          row("d", "core.u", "pass", "warning"), row("e", "core.v", "fail", "warning", 3)]
hist = history_of(first, second)
trend = run_trend(hist)
check("one line per run, oldest first, with the score of src/analytics/scores.py",
      [t["score"] for t in trend] == [overall(first)["score"], overall(second)["score"]] and trend[0]["started_at"] < trend[1]["started_at"])
check("failing rows and failed checks are counted per run",
      (trend[0]["failing rows"], trend[0]["checks failed"], trend[1]["failing rows"], trend[1]["checks failed"]) == (14, 2, 9, 2))
check("change() is the latest value minus the one before it",
      change(trend, "score") == round(trend[1]["score"] - trend[0]["score"], 1) and change(trend, "failing rows") == -5)
check("change() is None with one run or a missing score", change(trend[:1]) is None and change([{"score": None}, {"score": 50}]) is None)
check("an empty run has no score and does not break the trend", run_trend(history_of([]))[0]["score"] is None)
latest = {l["table"]: l["score"] for l in latest_table_scores(hist)}
check("the table scores come from the newest run, the lowest first",
      latest["core.u"] == 100.0 and latest["core.v"] == 0.0 and latest_table_scores(hist)[0]["table"] == "core.v" and latest_table_scores([]) == [])
points = table_trend(hist, ["core.u"])
check("a table's score is followed run after run, and only for the tables asked for",
      [p["score"] for p in points] == [overall([r for r in first if r["table_name"] == "core.u"])["score"], 100.0]
      and {p["table"] for p in points} == {"core.u"})
check("failing rows per table are split by severity, the biggest first",
      failing_by_table(first) == [{"table": "core.t", "error": 10, "warning": 0, "info": 0, "total": 10},
                                  {"table": "core.u", "error": 0, "warning": 0, "info": 4, "total": 4}])
check("an unknown severity counts like a warning, and checks that passed add nothing",
      failing_by_table([row("x", "t", "fail", "odd", 5), row("y", "t", "pass", "error", 9)])[0]["warning"] == 5)
check("failed checks and rows per severity, always in the order error, warning, info",
      severity_totals(second) == [{"severity": "error", "failed checks": 1, "failing rows": 6},
                                  {"severity": "warning", "failed checks": 1, "failing rows": 3},
                                  {"severity": "info", "failed checks": 0, "failing rows": 0}])
moving = {l["check"]: l["moving"] for l in keep_failing(hist)}
check("how each check is moving: fewer rows, fixed, new", moving == {"a": "fewer rows", "c": "fixed", "e": "new"})
check("a check that always passed is not listed", "b" not in moving and "d" not in moving)
check("checks that fail now come first, the fixed ones last", [l["check"] for l in keep_failing(hist)] == ["a", "e", "c"])
grown = {l["check"]: l["moving"] for l in keep_failing(history_of(second, [row("a", "core.t", "fail", "error", 20), row("e", "core.v", "fail", "warning", 3)]))}
check("more rows, and the same rows", grown == {"a": "more rows", "e": "same"})
gone = {l["check"]: l["moving"] for l in keep_failing(history_of(first, [row("b", "core.t", "pass")]))}
check("a check that failed and is missing from the latest run is marked as such", gone == {"a": "not in the latest run", "c": "not in the latest run"})
runs_text = {l["check"]: (l["failed"], l["ran"]) for l in keep_failing(hist)}
check("'failed in X of Y runs' counts the runs in which the check was judged", runs_text == {"a": (2, 2), "c": (1, 2), "e": (1, 1)})

# ---- 2. the demo history, made from one real run on the minibank copy
def memory_engine():
    return create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})


source = make_minibank()
meta = scan(source, "minibank")
real = run_checks(source, load_checks("src/checks/packs/bankdemo.yml"), meta)
now = datetime(2026, 6, 15, 8, 0, 0)
demo = build_demo_runs(real, now, "BankDemo", "sqlite")
check("eight demo runs, one a week, the oldest first, the newest at the given time",
      len(demo) == len(FACTORS) == 8 and demo[-1][0].started_at == now and demo[0][0].started_at == datetime(2026, 4, 27, 8, 0, 0)
      and all(demo[i][0].started_at < demo[i + 1][0].started_at for i in range(7)))
check("every demo run carries the demo job name, so it can never be mistaken for a real job", {r.pack_name for r, _ in demo} == {DEMO_JOB})
check("the newest demo run is the real run, unchanged",
      [(r.check_id, r.status, r.failed_rows) for r in demo[-1][1]] == [(r.check_id, r.status, r.failed_rows) for r in real])
failing_rows = [summarize(rs)["failed_rows"] for _, rs in demo]
check("older runs have more failing rows than the newer ones (as if the data had been cleaned)",
      all(failing_rows[i] >= failing_rows[i + 1] for i in range(7)) and failing_rows[0] > failing_rows[-1])
passing_today = [r.check_id for r in real if r.status == "pass" and r.check_type != "column_type" and r.total_rows]
early_fails = [r.check_id for r in demo[0][1] if r.status == "fail" and r.check_id in passing_today]
check("the oldest runs also have the checks that pass today failing, and the newest runs do not",
      passing_today and set(early_fails) == set(passing_today) and not [r for r in demo[-1][1] if r.check_id in passing_today and r.status != "pass"]
      and not [r for r in demo[4][1] if r.check_id in passing_today and r.status != "pass"])
check("no demo run has more failing rows than rows examined",
      all(r.total_rows is None or r.failed_rows <= r.total_rows for _, rs in demo for r in rs))
check("the real results are not changed by making the copies", [(r.check_id, r.status, r.failed_rows) for r in real] == [(r.check_id, r.status, r.failed_rows) for r in run_checks(source, load_checks("src/checks/packs/bankdemo.yml"), meta)])

# ---- 3. saving, reading back, and the dashboard numbers from the saved history
store = ResultStore(memory_engine())
store.create()
other = RunInfo(database_name="BankDemo", dialect="sqlite", pack_name="nightly", started_at=datetime(2026, 6, 14, 3, 0, 0))
store.save(other, real)
for run, copy in demo:
    store.save(run, copy)
check("jobs with saved runs, the one with the newest run first", jobs_with_runs(store) == [DEMO_JOB, "nightly"])
history = load_history(store, DEMO_JOB, 20)
check("load_history reads one job only, oldest first, with all of its results",
      len(history) == 8 and all(job_of(h["run"]) == DEMO_JOB for h in history) and all(len(h["rows"]) == len(real) for h in history)
      and [h["run"]["started_at"] for h in history] == sorted(h["run"]["started_at"] for h in history))
check("load_history can take the latest runs only", [h["run"]["run_id"] for h in load_history(store, DEMO_JOB, 3)] == [h["run"]["run_id"] for h in history[-3:]])
check("the samples of bad rows are not read for the dashboard", all("sample_rows" not in r for h in history for r in h["rows"]))
check("without a job name, the runs of all jobs are read", len(load_history(store, None, 50)) == 9 and load_history(store, "no such job") == [])
saved = run_trend(history)
check("the score of the newest saved run equals the score of the run itself", saved[-1]["score"] == overall(from_check_results(real))["score"])
check("the score gets better from the oldest run to the newest", saved[0]["score"] < saved[-1]["score"] and change(saved, "score") >= 0)
check("the same numbers come back from the database as from memory",
      [t["failing rows"] for t in saved] == failing_rows and [t["checks failed"] for t in saved] == [summarize(rs)["fail"] for _, rs in demo])
states = {l["moving"] for l in keep_failing(history)}
check("in the saved demo history, checks are fixed or have fewer rows, and none is new or worse",
      "fixed" in states and states <= {"fixed", "fewer rows", "same"})

# ---- 4. the demo history can be made again without piling up
check("remove_old_demo_runs removes the demo runs only", remove_old_demo_runs(store) == 8 and jobs_with_runs(store) == ["nightly"])
check("the other job and its results are untouched", len(load_history(store, "nightly", 5)[0]["rows"]) == len(real))
for run, copy in build_demo_runs(real, now, "BankDemo", "sqlite"):
    store.save(run, copy)
check("after saving again there are eight demo runs, not sixteen", len(load_history(store, DEMO_JOB, 50)) == 8)

for label, ok in results:
    print(f"{'ok  ' if ok else 'FAIL'} {label}")
print(f"\n{sum(ok for _, ok in results)} of {len(results)} passed")
raise SystemExit(0 if all(ok for _, ok in results) else 1)
