"""Self-test for the quality score per table and for the job status. Needs no SQL Server and no browser.

Usage: python -m scripts.check_analytics
"""
import os
from datetime import datetime

from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from src.analytics.scores import (NO_TABLE, checks_of_table, from_check_results, overall, rating, score_of,
                                  table_scores)
from src.checks.definition import load_checks
from src.checks.runner import run_checks
from src.checks.sample_db import make_minibank
from src.inspector.scan import scan
from src.jobs.status import latest_runs, run_status, stores_for_reading
from src.results.store import ResultStore, RunInfo

results = []


def check(label, ok):
    results.append((label, bool(ok)))


def row(check_id, table, status, severity="warning", failed=0, total=100, pct=None):
    return {"check_id": check_id, "check_type": "not_null", "table_name": table, "column_names": "c",
            "severity": severity, "status": status, "total_rows": total, "failed_rows": failed,
            "failed_pct": pct, "error_message": ""}


# ---- 1. the rule, on hand-made rows
check("all checks passed: score 100", score_of([row("a", "t", "pass"), row("b", "t", "pass")]) == 100.0)
check("one of two equal checks failed: score 50", score_of([row("a", "t", "pass"), row("b", "t", "fail")]) == 50.0)
check("an error-severity failure counts three times a warning failure",
      score_of([row("a", "t", "pass", "warning"), row("b", "t", "fail", "error")]) == 40.0)
check("an info failure counts only once",
      score_of([row("a", "t", "pass", "warning"), row("b", "t", "fail", "info")]) == 66.7)
check("a check that could not run is not counted either way",
      score_of([row("a", "t", "pass"), row("b", "t", "error"), row("c", "t", "skipped")]) == 100.0)
check("nothing could be judged: no score", score_of([row("a", "t", "error")]) is None and score_of([]) is None)
check("an unknown severity weighs like a warning", score_of([row("a", "t", "pass", "odd"), row("b", "t", "fail", "warning")]) == 50.0)
check("ratings: 95 good, 80 watch, below that poor, none for no score",
      [rating(x) for x in (100, 95, 94.9, 80, 79.9, 0, None)] == ["Good", "Good", "Watch", "Watch", "Poor", "Poor", "No checks"])

hand = [row("n1", "core.a", "pass"), row("n2", "core.a", "fail", "error", failed=30, pct=3.0),
        row("n3", "core.b", "pass"), row("n4", "core.b", "pass", "error"),
        row("n5", "core.c", "error"), row("sql", "", "fail", "warning", failed=7, total=None)]
lines = {l["table"]: l for l in table_scores(hand)}
check("a table with a failed error check scores 40 (2 of 5 weight)", lines["core.a"]["score"] == 40.0 and lines["core.a"]["rating"] == "Poor")
check("a table where everything passed scores 100", lines["core.b"]["score"] == 100.0 and lines["core.b"]["rating"] == "Good")
check("a table whose only check could not run has no score but says so",
      lines["core.c"]["score"] is None and lines["core.c"]["could not run"] == 1 and lines["core.c"]["rating"] == "No checks")
check("custom SQL without a table gets a line of its own", NO_TABLE in lines and lines[NO_TABLE]["failing rows"] == 7)
check("the line names the biggest problem and the worst percentage",
      lines["core.a"]["biggest problem"] == "n2" and lines["core.a"]["worst failed %"] == 3.0 and lines["core.b"]["biggest problem"] == "")
order = [l["table"] for l in table_scores(hand)]
check("the worst table comes first and tables without a score come last", order == [NO_TABLE, "core.a", "core.b", "core.c"])
top = overall(hand)
check("overall counts tables by rating", top["tables"] == 4 and top["by rating"]["Poor"] == 2 and top["by rating"]["Good"] == 1)
check("overall adds up the failing rows", top["failing rows"] == 37)
detail = checks_of_table(hand, "core.a")
check("a table's checks list failures first", [d["check"] for d in detail] == ["n2", "n1"] and detail[0]["weight"] == 3)
check("the checks of the custom-SQL line can be listed", [d["check"] for d in checks_of_table(hand, NO_TABLE)] == ["sql"])

# ---- 2. on the BankDemo copy: the same answer for a fresh run and for a saved run
engine = make_minibank()
pack = load_checks("src/checks/packs/bankdemo.yml")
ran = run_checks(engine, pack, scan(engine, "mini"))        # the scan lets the column_type check run
fresh = from_check_results(ran)
scores = {l["table"]: l for l in table_scores(fresh)}
failing_tables = {r.table for r in ran if r.status == "fail"}
check("every table with a failed check scores below 100", all(scores[t]["score"] < 100 for t in failing_tables))
check("overall: 17 checks, 15 failed, 444 failing rows",
      (overall(fresh)["checks"], overall(fresh)["failed"], overall(fresh)["failing rows"]) == (17, 15, 444))
check("the customer table lists its failing checks",
      sum(d["status"] == "FAIL" for d in checks_of_table(fresh, "core.customer")) == scores["core.customer"]["failed"] > 0)

memory = ResultStore(create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}))
memory.create()
run = RunInfo(database_name="mini", dialect="sqlite", pack_name="bankdemo_daily")
memory.save(run, ran)
saved = memory.get_results(run.run_id)
check("a saved run is scored exactly like the run that was just made", table_scores(saved) == table_scores(fresh))

# ---- 3. the status of each job
older = RunInfo(database_name="mini", dialect="sqlite", pack_name="clean_job", started_at=datetime(2026, 1, 1))
memory.save(older, [r for r in ran if r.status == "pass"])
newer = RunInfo(database_name="mini", dialect="sqlite", pack_name="bankdemo_daily", started_at=datetime(2099, 1, 1))
memory.save(newer, ran)
other = ResultStore(create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}))
other.create()
other.save(RunInfo(database_name="mini", dialect="sqlite", pack_name="clean_job", started_at=datetime(2050, 1, 1)),
           [r for r in ran if r.status == "pass"])
latest = latest_runs({"first": memory, "second": other})
check("the newest run of each job is found across places", latest["bankdemo_daily"]["run_id"] == newer.run_id and latest["bankdemo_daily"]["place"] == "first")
check("a newer run in another place wins", latest["clean_job"]["place"] == "second")
check("a run without a job name is ignored", "" not in latest)
check("status: fail, pass, never run", [run_status(latest["bankdemo_daily"]), run_status(latest["clean_job"]), run_status(None)] == ["FAIL", "PASS", "NEVER RUN"])
empty = ResultStore(create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}))
check("a place with no tables yet is skipped, not an error", latest_runs({"empty": empty}) == {})
check("a place that cannot be reached is skipped",
      latest_runs({"broken": ResultStore(create_engine("sqlite:////no_such_folder/x.db"))}) == {})

saved_ops = os.environ.pop("OPS_DSN", None)
stores, problems = stores_for_reading(["checked", "local", "env:NOT_SET_ANYWHERE", "bad:thing"], checked_engine=None)
check("places that cannot be opened are listed with a reason", stores == {} and len(problems) == 4)
stores, problems = stores_for_reading(["checked", "checked"], checked_engine=engine)
check("'checked' opens with the engine of page 1, once", list(stores) == ["checked"] and problems == [])
if saved_ops:
    os.environ["OPS_DSN"] = saved_ops

print()
for label, ok in results:
    print(f"{'ok  ' if ok else 'FAIL'} {label}")
print(f"\n{sum(ok for _, ok in results)} of {len(results)} passed")
raise SystemExit(0 if all(ok for _, ok in results) else 1)
