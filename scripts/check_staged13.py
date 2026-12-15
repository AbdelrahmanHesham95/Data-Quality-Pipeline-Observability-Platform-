"""Self-test of Phase 13.4 (second patch): the staging copy is scanned with the second login, which may read only the
staging schema. It needs no database server: SQLite stands in, and a login that may not read the source's schema `core`
is made with SQLite's authorizer.

Usage: python -m scripts.check_staged13
"""
import logging
import os
import sqlite3
import tempfile
import warnings

logging.disable(logging.CRITICAL)
warnings.filterwarnings("ignore")
from sqlalchemy import create_engine, event

from src.checks.definition import CheckDef
from src.checks.sample_db import make_minibank
from src.flow import runner
from src.flow.job import Job
from src.flow.runner import run_job
from src.inspector.scan import scan
from src.warehouse import targets

for name in [n for names in targets.ENV_NAMES.values() for n in names]:
    os.environ.pop(name, None)
results = []


def check(label, ok, detail=""):
    results.append((label, bool(ok)))
    if not ok and detail:
        print("       " + str(detail)[:600])


FILES = tempfile.TemporaryDirectory()
SOURCE = make_minibank()
STAGING = f"{FILES.name}/stg_minibank.db"
SPEC = {"kind": "postgresql", "host": "db", "port": 5432, "database": "BankDemo", "user": "reader", "password_env": "DQ_R"}
WSPEC = {**SPEC, "user": "writer", "password_env": "DQ_W"}
ENV = {"DQ_R": "read-1", "DQ_W": "write-2"}

# the second login: the staging schema and its own warehouse schemas are its own, `core` is the source's and is closed to it
LIMITED = create_engine(f"sqlite:///{FILES.name}/limited.db")


@event.listens_for(LIMITED, "connect")
def attach(dbapi_connection, _):
    dbapi_connection.execute(f"ATTACH DATABASE '{FILES.name}/core.db' AS core")
    dbapi_connection.execute(f"ATTACH DATABASE '{STAGING}' AS stg_minibank")
    for schema in ("curated", "curated_reject", "dq_load"):
        dbapi_connection.execute(f"ATTACH DATABASE '{FILES.name}/{schema}.db' AS {schema}")
    dbapi_connection.set_authorizer(
        lambda action, arg1, arg2, db, source: sqlite3.SQLITE_DENY if db == "core" and action == sqlite3.SQLITE_READ
        else sqlite3.SQLITE_OK)


with sqlite3.connect(f"{FILES.name}/core.db") as plain:
    plain.execute("CREATE TABLE account (account_id INTEGER PRIMARY KEY, balance REAL)")


def job():
    made = Job(name="typed", source=SPEC, staging=WSPEC)
    made.schemas = {**made.schemas, "staging": "stg_minibank"}
    for name in ("core.customer", "core.account"):
        made.selection.add(name)
    made.checks = [CheckDef(id="c_type", type="column_type", table="core.account", columns=["balance"],
                            params={"expected": ["decimal"]}, severity="warning")]
    return made


def run():
    log = []
    real = runner.connect
    runner.connect = lambda c: (SOURCE, "") if c.user == "reader" else (LIMITED, "")
    try:
        return run_job(job(), ENV, False, say=log.append), log
    finally:
        runner.connect = real


first, log = run()          # the copy is made first, so that there is a staging schema to scan
try:
    scan(LIMITED, "limited", keep_schemas=("stg_minibank",))
    whole_scan_works = True
except Exception:
    whole_scan_works = False
check("a login that may not read the source cannot scan the whole database (this is what went wrong before)",
      not whole_scan_works)
only = scan(LIMITED, "limited", keep_schemas=("stg_minibank",), only_schemas=("STG_minibank",))
check("a scan that names only_schemas reads those schemas and no others, whatever the case of the name",
      only.schemas == ["stg_minibank"] and {"core_customer", "core_account"} <= {t.name for t in only.tables},
      f"{only.schemas} {[t.name for t in only.tables]}")
check("a job with a column-type check, staged in the source's own database with a login that may read only the staging "
      "schema, runs to the end and the check is answered",
      first.ok and any(c["check"] == "c_type" for c in first.tables["checks"]), "\n".join(log[-8:]))
check("a scan that names no only_schemas reads every schema as before",
      {"core", "ref", "lab"} <= set(scan(SOURCE, "source").schemas))

for label, ok in results:
    print(f"{'ok  ' if ok else 'FAIL'} {label}")
passed = sum(ok for _, ok in results)
print(f"\n{passed} of {len(results)} passed")
raise SystemExit(0 if passed == len(results) else 1)
