"""Self-test of Phase 13.4: the tool's own staging schemas are not part of the source.

It needs no database server and no browser. SQLite stands in for the databases (one engine plays the source and the
second login at once, with the staging schema attached to it).

Usage: python -m scripts.check_final13
"""
import logging
import os
import tempfile
import warnings

logging.disable(logging.CRITICAL)
warnings.filterwarnings("ignore")
from sqlalchemy import create_engine, event, text

from src.checks.definition import CheckDef
from src.checks.sample_db import make_minibank
from src.flow import runner
from src.flow.catalog import scan_catalog
from src.flow.job import Job
from src.flow.runner import run_job
from src.inspector.portable import TOOL_PREFIXES, is_excluded
from src.inspector.scan import scan
from src.warehouse import targets
import scripts.check_databases as comparison

for name in [n for names in targets.ENV_NAMES.values() for n in names]:
    os.environ.pop(name, None)
results = []


def check(label, ok, detail=""):
    results.append((label, bool(ok)))
    if not ok and detail:
        print("       " + str(detail)[:600])


# ---- 1. the rule ------------------------------------------------------------------------------------------------
kinds = ("postgresql", "mssql", "oracle", "teradatasql", "sqlite")
check("a schema that starts with stg_ is skipped by a scan, on every database type and in any case",
      all(is_excluded(name, kind) for kind in kinds for name in ("stg_bankdemo", "STG_BANKDEMO", "Stg_Oracle")))
check("a schema that only looks a little like it is not skipped (stg, stage, my_stg_x, staging)",
      not any(is_excluded(name, kind) for kind in kinds for name in ("stg", "stage", "my_stg_x", "staging", "core")))
check("the old rules still hold: dq and the engine's own schemas are skipped, a business schema is not",
      is_excluded("dq", "postgresql") and is_excluded("SYS", "oracle") and is_excluded("information_schema", "mssql")
      and not is_excluded("core", "postgresql") and TOOL_PREFIXES == ("stg_",))
check("a schema named in keep_schemas is read, whatever it is called (the tool reads its own staging copy that way)",
      not is_excluded("STG_X", "oracle", keep=("stg_x",)) and is_excluded("stg_y", "oracle", keep=("stg_x",)))

# ---- 2. a scan of a database that holds a staging copy -----------------------------------------------------------
FILES = tempfile.TemporaryDirectory()
STAGING_FILE = f"{FILES.name}/stg_minibank.db"
SOURCE = make_minibank()
before = scan_catalog(SOURCE, "minibank")
with SOURCE.begin() as conn:                              # the source can see the staging area, as in one database
    conn.execute(text(f"ATTACH DATABASE '{STAGING_FILE}' AS stg_minibank"))
    conn.execute(text("CREATE TABLE stg_minibank.leftover (n INTEGER)"))
after = scan_catalog(SOURCE, "minibank")
check("the scan finds the same schemas, tables and views when the database holds a staging area",
      {t.full_name for t in before.tables} == {t.full_name for t in after.tables} and before.schemas == after.schemas
      and not any(s.lower().startswith("stg_") for s in after.schemas),
      f"{sorted({t.full_name for t in after.tables} ^ {t.full_name for t in before.tables})}")
check("what the scan found is still the lab: the core, ref and lab schemas",
      {"core.customer", "core.account", "ref.currency", "lab.answer_key"} <= {t.full_name for t in after.tables})

read_back = scan(SOURCE, "minibank", keep_schemas=("stg_minibank",))
check("a scan that names the staging schema in keep_schemas does read it (and a plain scan does not)",
      "stg_minibank" in read_back.schemas and "stg_minibank" not in scan(SOURCE, "minibank").schemas,
      str(read_back.schemas))

# ---- 3. the same job twice in one database ------------------------------------------------------------------------
SPEC = {"kind": "postgresql", "host": "db", "port": 5432, "database": "BankDemo", "user": "reader", "password_env": "DQ_R"}
WSPEC = {**SPEC, "user": "writer", "password_env": "DQ_W"}
ENV = {"DQ_R": "read-1", "DQ_W": "write-2"}
WRITER = create_engine(f"sqlite:///{FILES.name}/writer.db")


@event.listens_for(WRITER, "connect")
def attach(dbapi_connection, _):
    for schema in ("curated", "curated_reject", "dq_load"):
        dbapi_connection.execute(f"ATTACH DATABASE '{FILES.name}/{schema}.db' AS {schema}")
    dbapi_connection.execute(f"ATTACH DATABASE '{STAGING_FILE}' AS stg_minibank")


def job():
    made = Job(name="twice", source=SPEC, staging=WSPEC)
    made.schemas = {**made.schemas, "staging": "stg_minibank"}
    for name in ("core.customer", "core.account"):
        made.selection.add(name)
    made.checks = [CheckDef(id="c_range", type="range", table="core.account", columns=["balance"], params={"min": 0},
                            severity="error")]
    return made


def run():
    log = []
    real = runner.connect
    runner.connect = lambda c: (SOURCE, "") if c.user == "reader" else (WRITER, "")
    try:
        return run_job(job(), ENV, False, say=log.append), log
    finally:
        runner.connect = real


def found(report):
    return next(l for s in report.steps if s.name.startswith("3.") for l in s.lines if l.startswith("found "))


first, log1 = run()
second, log2 = run()
check("the first run copies into stg_minibank and succeeds", first.ok, "\n".join(log1[-8:]))
check("a second run of the same job, after the copy exists, also succeeds", second.ok, "\n".join(log2[-8:]))
check("both runs find the same number of tables in the source (the staging copy is not counted)",
      found(first) == found(second) and found(first) == f"found {len(before.tables)} tables; 2 are selected",
      f"{found(first)} / {found(second)}")
with WRITER.connect() as conn:
    staged = conn.execute(text("SELECT COUNT(*) FROM stg_minibank.core_account")).scalar_one()
check("the staging copy is there, with all the rows of the source table", staged == 3000, str(staged))

# ---- 4. the comparison of the three databases ----------------------------------------------------------------------
check("the Phase 7 comparison reads schemas through the same scan, so it skips staging schemas too",
      comparison.scan.__module__ == "src.inspector.scan")

for label, ok in results:
    print(f"{'ok  ' if ok else 'FAIL'} {label}")
passed = sum(ok for _, ok in results)
print(f"\n{passed} of {len(results)} passed")
raise SystemExit(0 if passed == len(results) else 1)
