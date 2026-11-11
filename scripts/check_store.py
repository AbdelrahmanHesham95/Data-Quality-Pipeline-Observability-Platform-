"""Self-test for the results store, on SQLite. Needs no SQL Server.
Also checks that the table definitions compile for SQL Server, PostgreSQL and Oracle.

Usage: python -m scripts.check_store
"""
from datetime import datetime

from sqlalchemy import create_engine, event, inspect
from sqlalchemy.dialects import mssql, oracle, postgresql
from sqlalchemy.pool import StaticPool
from sqlalchemy.schema import CreateTable

from src.checks.definition import load_checks
from src.checks.runner import CheckResult, run_checks
from src.checks.sample_db import make_minibank
from src.results.schema import build_tables
from src.inspector.model import Column, DatabaseMeta, Table
from src.results.store import ResultStore, RunInfo

results_list = []


def check(label, ok):
    results_list.append((label, bool(ok)))


def memory_engine(attach_schema=None):
    """A throwaway SQLite database; optionally with a second one attached as a schema."""
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    if attach_schema:
        @event.listens_for(engine, "connect")
        def attach(dbapi_connection, _):
            dbapi_connection.execute(f"ATTACH DATABASE ':memory:' AS {attach_schema}")
    return engine


# ---- 1. one definition becomes the right DDL for every database
RESERVED = {"table", "column", "comment", "level", "date", "number", "size", "user", "order", "group",
            "index", "key", "default", "check", "file", "start", "end", "row", "rows", "type", "name"}
for label, dialect, expect in [("SQL Server", mssql.dialect(), "NVARCHAR(max)"),
                               ("PostgreSQL", postgresql.dialect(), "TEXT"),
                               ("Oracle", oracle.dialect(), "CLOB")]:
    ddl = " ".join(str(CreateTable(t).compile(dialect=dialect)) for t in build_tables("dq"))
    check(f"{label}: DDL compiles, JSON text becomes {expect}", expect in ddl and "dq.dq_check_result" in ddl)
runs_t, res_t = build_tables("dq")
names = {c.name for t in (runs_t, res_t) for c in t.columns} | {runs_t.name, res_t.name}
check("no table or column name is a reserved word", not names & RESERVED)
check("every name is 30 characters or fewer", all(len(n) <= 30 for n in names))

# ---- 2. run some checks on the BankDemo copy, then save them
source = make_minibank()
pack = load_checks("src/checks/packs/bankdemo.yml")
meta = DatabaseMeta("mini", "sqlite", tables=[Table("core", "account", columns=[Column("balance", "decimal(18,2)", "decimal")])])
results = run_checks(source, pack, meta)

store = ResultStore(memory_engine())
store.create()
store.create()                                       # running it twice must be harmless
check("create() is safe to repeat", set(inspect(store.engine).get_table_names()) == {"dq_run", "dq_check_result"})

run = RunInfo(database_name="BankDemo", dialect="mssql", pack_name="bankdemo")
store.save(run, results)
saved = store.get_run(run.run_id)
check("run summary: 17 checks, 2 pass, 15 fail", (saved["checks_total"], saved["checks_passed"], saved["checks_failed"]) == (17, 2, 15))
check("run summary: 444 failing rows in total", saved["failed_rows_total"] == 444)
check("run remembers which database was checked", saved["database_name"] == "BankDemo" and saved["pack_name"] == "bankdemo")
rows = {r["check_id"]: r for r in store.get_results(run.run_id)}
check("every check result was saved", len(rows) == 17)
r = rows["null_channel"]
check("counts and percent round trip (206 of 20000 = 1.03)", (r["total_rows"], r["failed_rows"], r["failed_pct"]) == (20000, 206, 1.03))
check("the sample round trips (key first, 20 rows)", r["sample_columns"] == ["transaction_id", "channel"] and len(r["sample_rows"]) == 20)
check("sample of orphan_account_id starts at transaction 499", rows["orphan_account_id"]["sample_rows"][0] == [499, 900499])
check("a passing check saves no sample", rows["customer_has_rows"]["sample_rows"] == [] and rows["customer_has_rows"]["status"] == "pass")
check("dates in a sample are saved as text", isinstance(rows["future_birth_date"]["sample_rows"][0][1], str))

# ---- 3. several runs, newest first
second = RunInfo(database_name="BankDemo", dialect="mssql", started_at=datetime(2099, 1, 1))
store.save(second, results[:3])
listed = store.list_runs()
check("two runs are listed, newest first", [x["run_id"] for x in listed] == [second.run_id, run.run_id])
check("each run keeps its own results", len(store.get_results(second.run_id)) == 3 and len(store.get_results(run.run_id)) == 17)

# ---- 4. all or nothing
twice = RunInfo(database_name="X", dialect="mssql")
try:
    store.save(twice, [results[0], results[0]])      # same check twice: breaks the primary key
    failed_save = False
except Exception:
    failed_save = True
check("a failing save is refused", failed_save)
check("...and leaves nothing behind (no run row, no result rows)",
      store.get_run(twice.run_id) is None and store.get_results(twice.run_id) == [])

# ---- 5. unicode, errors, unknown totals
odd = [CheckResult("arabic", "pattern", "s.t", ["name"], "warning", "اسم العميل", "fail", 10, 1, 10.0,
                   sample_columns=["id", "name"], sample_rows=[[1, "محمد أحمد"]]),
       CheckResult("broken", "not_null", "s.t", ["x"], "error", "", "error", error="invalid object name"),
       CheckResult("sqlonly", "custom_sql", "", [], "warning", "", "fail", None, 7, None)]
u = RunInfo(database_name="X", dialect="mssql")
store.save(u, odd)
got = {x["check_id"]: x for x in store.get_results(u.run_id)}
check("Arabic text survives", got["arabic"]["sample_rows"] == [[1, "محمد أحمد"]] and got["arabic"]["description"] == "اسم العميل")
check("an error result keeps its message", got["broken"]["status"] == "error" and got["broken"]["error_message"] == "invalid object name")
check("unknown totals are saved as NULL", got["sqlonly"]["total_rows"] is None and got["sqlonly"]["failed_pct"] is None)

# ---- 6. the sample is capped, and can be filtered before saving
big = CheckResult("big", "not_null", "s.t", ["a"], "warning", "", "fail", 1000, 500, 50.0,
                  sample_columns=["a"], sample_rows=[[i] for i in range(500)])
capped = ResultStore(memory_engine(), max_sample_rows=100); capped.create()
b = RunInfo(database_name="X", dialect="mssql"); capped.save(b, [big])
check("at most 100 sample rows are saved by default", len(capped.get_results(b.run_id)[0]["sample_rows"]) == 100)
hidden = ResultStore(memory_engine(), sample_filter=lambda r: (["a"], [["***"] for _ in r.sample_rows[:2]])); hidden.create()
h = RunInfo(database_name="X", dialect="mssql"); hidden.save(h, [big])
check("a sample filter decides what is saved", hidden.get_results(h.run_id)[0]["sample_rows"] == [["***"], ["***"]])

# ---- 7. a named schema (like dq), and a clear message when it cannot be created
inside = ResultStore(memory_engine("dq"), schema="dq"); inside.create()
i = RunInfo(database_name="X", dialect="mssql"); inside.save(i, results[:2])
check("tables live inside the named schema", inspect(inside.engine).has_table("dq_run", schema="dq") and len(inside.get_results(i.run_id)) == 2)
try:
    ResultStore(memory_engine(), schema="nowhere").create()
    message = ""
except RuntimeError as exc:
    message = str(exc)
check("a missing schema that cannot be created gives a clear error", "schema 'nowhere'" in message)

failed = 0
for label, ok in results_list:
    failed += not ok
    print(f"{'ok  ' if ok else 'FAIL'} {label}")
print(f"\n{len(results_list) - failed} of {len(results_list)} passed")
raise SystemExit(1 if failed else 0)
