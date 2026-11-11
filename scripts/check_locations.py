"""Self-test for result locations, on SQLite. Needs no SQL Server or Postgres.

Usage: python -m scripts.check_locations
"""
import os
import tempfile

from sqlalchemy import create_engine, event
from sqlalchemy.pool import StaticPool

from src.checks.definition import load_checks
from src.checks.runner import run_checks
from src.checks.sample_db import make_minibank
from src.results.locations import ResultLocation, build_store, parse_location, save_everywhere
from src.results.store import RunInfo

results_list = []


def check(label, ok):
    results_list.append((label, bool(ok)))


def raises(fn, text):
    try:
        fn()
    except ValueError as exc:
        return text in str(exc)
    return False


def memory_with_dq():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})

    @event.listens_for(engine, "connect")
    def attach(dbapi_connection, _):
        dbapi_connection.execute("ATTACH DATABASE ':memory:' AS dq")
    return engine


# ---- 1. reading a location spec
check("'checked' means the dq schema of the checked database", parse_location("checked").schema == "dq")
check("'local' means the tool's own database", parse_location("local").kind == "local")
loc = parse_location("url:postgresql://user:secret@host/db")
check("a URL location never shows the password", loc.kind == "url" and "secret" not in loc.label and "host/db" in loc.label)
os.environ["DQ_TEST_URL"] = "sqlite://"
check("env:NAME reads the URL from an environment variable", parse_location("env:DQ_TEST_URL").url == "sqlite://")
check("a missing environment variable is explained", raises(lambda: parse_location("env:DQ_NOT_SET_ANYWHERE"), "not set"))
check("an unknown location lists the choices", raises(lambda: parse_location("ftp:somewhere"), "Choose from"))
check("'checked' without an engine is explained", raises(lambda: build_store(parse_location("checked")), "needs the engine"))
os.environ["OPS_DSN"] = "postgresql://dq:pw@postgres:5432/warehouse"
local = build_store(parse_location("local"))
check("'local' uses OPS_DSN and the dq schema", local.engine.url.host == "postgres" and local.schema == "dq")

# ---- 2. one run, saved to three places at once, one of them broken
source = make_minibank()
results = run_checks(source, load_checks("src/checks/packs/bankdemo.yml"))
blank = lambda r: ([], [])
with tempfile.TemporaryDirectory() as folder:
    stores = {
        "checked": build_store(ResultLocation("checked", schema="dq"), checked_engine=memory_with_dq(), sample_filter=blank),
        "file": build_store(parse_location(f"url:sqlite:///{folder}/results.db"), sample_filter=blank),
        "broken": build_store(parse_location("url:sqlite:////no/such/folder/results.db"), sample_filter=blank),
    }
    run = RunInfo(database_name="BankDemo", dialect="mssql", pack_name="bankdemo")
    outcome = save_everywhere(stores, run, results)

    check("the checked place saved", outcome["checked"] == "")
    check("the file place saved", outcome["file"] == "")
    check("the broken place reports a problem", outcome["broken"] != "")
    a, b = stores["checked"], stores["file"]
    check("both good places hold the same run", a.get_run(run.run_id) == b.get_run(run.run_id) and a.get_run(run.run_id) is not None)
    check("both hold the same 17 results", a.get_results(run.run_id) == b.get_results(run.run_id) and len(a.get_results(run.run_id)) == 17)
    check("the run says 15 failed, 444 failing rows",
          (a.get_run(run.run_id)["checks_failed"], a.get_run(run.run_id)["failed_rows_total"]) == (15, 444))
    check("the finish time is identical in every place", a.get_run(run.run_id)["finished_at"] == b.get_run(run.run_id)["finished_at"])
    check("the sample filter kept every sample out of every place",
          all(r["sample_rows"] == [] for r in a.get_results(run.run_id) + b.get_results(run.run_id)))

    # running again adds a second run, it does not replace the first
    run2 = RunInfo(database_name="BankDemo", dialect="mssql", pack_name="bankdemo")
    save_everywhere({"checked": a, "file": b}, run2, results)
    check("a second run is kept next to the first", len(a.list_runs()) == 2 and len(b.list_runs()) == 2)
    b.engine.dispose()

failed = 0
for label, ok in results_list:
    failed += not ok
    print(f"{'ok  ' if ok else 'FAIL'} {label}")
print(f"\n{len(results_list) - failed} of {len(results_list)} passed")
raise SystemExit(1 if failed else 0)
