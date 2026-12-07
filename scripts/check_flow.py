"""Self-test of the guided flow's engine. It needs no database server: the source is the SQLite copy of BankDemo,
staging and the target are empty SQLite databases with the schemas attached. The four database types are tested
by what they would be told to do (the SQL that is written for each), not by connecting.

Usage: python -m scripts.check_flow

 1. the four database types: URLs, passwords kept out of every text, the column types of each database
 2. what to copy: tables, columns, filter, first N rows, hidden columns, search, and the saved form
 3. the staging copy: only the picked columns and rows, hidden values, the key always copied, the source untouched
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import warnings

import yaml

from sqlalchemy import Boolean, Column, DateTime, MetaData, String, Table, Text, create_engine, event, text
from sqlalchemy.dialects import mssql, oracle, postgresql
from sqlalchemy.engine import make_url
from sqlalchemy.schema import CreateTable

from src.checks.definition import load_checks
from src.checks.sample_db import make_minibank
from src.flow.catalog import scan_catalog
from src.flow.connections import Connection, connect
from src.checks.suggest import suggest_checks
from src.flow.checkpick import (apply_column_rows, column_rows, only_columns, profile_staged, set_ticks,
                                suggestions_for)
from src.flow import runner
from src.flow.copy import copy_tables, plan_copy
from src.flow.dialects import DEFAULT_PORT, KINDS, dba_script, explain, write_test
from src.flow.job import Job, JobError
from src.flow.runner import run_job
from src.flow.selection import Selection, TablePick, find_tables, sensitive_columns, validate_where
from src.flow.transform_pick import (add_change, change_text, changes_for, kinds_of_staged, needs_argument, parse_argument,
                                     parse_constant, preview, remove_change, transforms_yaml)
from src.inspector.portable import is_excluded
from src.results.masking import MaskPolicy
from src.staging.stage import StageOptions, run_staging_checks, staged_tables
from src.staging.transform import TableTransform, parse_transforms
from src.ui.logic import selected_checks
from src.warehouse.sample_target import make_warehouse

warnings.filterwarnings("ignore")
done = []


def _job_fails(text_):
    try:
        Job.from_yaml(text_)
    except JobError:
        return True
    return False


def _fails(op, text_):
    try:
        parse_argument(op, text_)
    except ValueError:
        return True
    return False


def check(label, ok, detail=""):
    done.append(bool(ok))
    print(f"{'ok  ' if ok else 'FAIL'} {label}" + (f"\n       {detail}" if detail and not ok else ""))


SECRET = "p@ss/w0rd!"


def one(engine, sql):
    with engine.connect() as conn:
        return conn.execute(text(sql)).scalar_one()


def rows(engine, sql):
    with engine.connect() as conn:
        return conn.execute(text(sql)).all()


def make_source():
    """The SQLite copy of BankDemo; every statement that would change it is written down."""
    source = make_minibank()
    writes = []

    @event.listens_for(source, "before_cursor_execute")
    def spy(conn, cursor, statement, params, context, executemany):
        if re.match(r"\s*(INSERT|UPDATE|DELETE|CREATE|DROP|ALTER|REPLACE)", statement, re.I):
            writes.append(statement[:60])

    return source, writes


# ---- 1. the four database types ---------------------------------------------------------------------
check("the four database types are known, with their usual ports",
      set(KINDS.values()) == {"postgresql", "mssql", "oracle", "teradata"}
      and DEFAULT_PORT == {"postgresql": 5432, "mssql": 1433, "oracle": 1521, "teradata": 1025})
urls = {}
for kind in KINDS.values():
    c = Connection(kind, "db.example.com", DEFAULT_PORT[kind], "" if kind == "teradata" else "name", "loader", SECRET)
    urls[kind] = c.url()
check("every type makes a URL for its own driver, and the password is escaped inside it",
      [urls[k].drivername for k in ("postgresql", "mssql", "oracle", "teradata")]
      == ["postgresql+psycopg2", "mssql+pyodbc", "oracle+oracledb", "teradatasql"]
      and all(make_url(u.render_as_string(hide_password=False)).password == SECRET for u in urls.values()))
td = Connection("teradata", "td.example.com", 1026, "sales", "u", "p")
check("Teradata: a different port and a default database go into the URL; the usual port is left out",
      dict(td.url().query) == {"DBS_PORT": "1026", "database": "sales"}
      and not dict(urls["teradata"].query))
c = Connection("oracle", "h", 1521, "FREEPDB1", "u", SECRET)
texts = [c.label, repr(c), str(c.public()), json.dumps(c.public()), str(c.problems())]
check("the password is in no label, repr, saved form or message", not any(SECRET in t for t in texts), str(texts))
check("a saved connection has no password, and comes back the same with the password given again",
      "password" not in c.public()
      and Connection.from_public(c.public(), SECRET).url() == c.url())
check("the problems are said in words: empty fields, a bad port, an unknown type",
      Connection("oracle", "", 1521, "", "", "").problems()
      == ["the server name (host) is empty", "the service name is empty", "the user name is empty",
          "the password is empty"]
      and Connection("mssql", "h", 70000, "d", "u", "p").problems() == ["the port must be a number between 1 and 65535"]
      and "unknown database type" in Connection("db2", "h", 1, "d", "u", "p").problems()[0]
      and Connection("teradata", "h", 1025, "", "u", "p").problems() == [])
engine, why = connect(Connection("postgresql", "127.0.0.1", 1, "d", "u", SECRET))
check("a server that cannot be reached is explained, without the password", engine is None and "Cannot reach" in why
      and SECRET not in why, why)
check("Teradata is labelled as not tried on a real system; the others are not",
      "could not be tried" in Connection("teradata").note and not Connection("oracle").note)

t = Table("x", MetaData(), Column("a", String()), Column("b", Text()), Column("c", Boolean()),
          Column("d", DateTime()), Column("e", String(50)), Column("f", String(9000)), schema="s")
ddl = {name: str(CreateTable(t).compile(dialect=d)) for name, d in
       (("oracle", oracle.dialect()), ("mssql", mssql.dialect()), ("postgresql", postgresql.dialect()))}
check("Oracle: a text column always has a length, a long one is a CLOB, a boolean is NUMBER(1), a date has fractions",
      "a VARCHAR2(4000)" in ddl["oracle"] and "e VARCHAR2(50 CHAR)" in ddl["oracle"] and "f CLOB" in ddl["oracle"]
      and "c NUMBER(1)" in ddl["oracle"] and "d TIMESTAMP" in ddl["oracle"], ddl["oracle"])
check("SQL Server: no old TEXT type, no rounded DATETIME",
      "b VARCHAR(max)" in ddl["mssql"] and "d DATETIME2(6)" in ddl["mssql"] and "TEXT" not in ddl["mssql"], ddl["mssql"])
check("PostgreSQL is left as it was", "b TEXT" in ddl["postgresql"] and "d TIMESTAMP WITHOUT TIME ZONE" in ddl["postgresql"])
check("the engine's own schemas are never offered: Teradata's too",
      is_excluded("DBC", "teradatasql") and is_excluded("sys_calendar", "teradatasql")
      and not is_excluded("sales", "teradatasql") and is_excluded("sys", "mssql"))
script = dba_script("oracle", ["stg", "curated"], "dq_loader")
check("the administrator's script for Oracle names the users, the quota and the rights",
      "CREATE USER stg NO AUTHENTICATION;" in script and "QUOTA UNLIMITED" in script
      and "GRANT CREATE ANY TABLE" in script and "dq_loader" in script
      and "CREATE DATABASE stg FROM dq_loader" in dba_script("teradata", ["stg"], "dq_loader"))
check("database errors come out in words, for the database they came from",
      "no right to create tables" in explain(Exception("ORA-01950: no privileges on tablespace"), "oracle")
      and "Teradata says" in explain(Exception("[Error 3524] The user does not have CREATE TABLE access"), "teradata")
      and "Teradata" not in explain(Exception("error 3524 rows"), "postgresql")
      and SECRET not in explain(Exception("login failed for " + SECRET), "mssql", SECRET))

# ---- 2. what to copy --------------------------------------------------------------------------------
source, writes = make_source()
meta = scan_catalog(source, "minibank")
check("the scan gives every table a row count, also where the catalog has none",
      all(t.row_count is not None for t in meta.tables) and meta.table("core.transaction").row_count == 20000)
check("a row filter is checked: one condition, no second statement, no comments, no SELECT",
      validate_where("") == [] and validate_where("status = 'ACTIVE' AND balance > 0") == []
      and validate_where("created_at > '2020-01-01'") == []
      and validate_where("a = 1; drop table x") and validate_where("a = 1 -- x") and validate_where("a in (select 1)")
      and validate_where("(a = 1"))
selection = Selection()
selection.add("core.customer").columns = ["full_name", "email", "national_id"]
selection.picks["core.customer"].hide = {"national_id": "hash", "email": "shape"}
selection.add("core.account")
selection.picks["core.account"].where = "status = 'ACTIVE'"
selection.picks["core.account"].row_limit = 100
customer = meta.table("core.customer")
check("the key columns are always copied, in the table's own order",
      selection.picks["core.customer"].chosen(customer) == ["customer_id", "national_id", "full_name", "email"]
      and selection.picks["core.account"].chosen(meta.table("core.account")) == [c.name for c in meta.table("core.account").columns])
check("a good selection has no problems", selection.problems(meta) == [], str(selection.problems(meta)))
bad = Selection({"core.customer": TablePick("core.customer", ["full_name", "nope"], {"full_name": "blur", "phone": "hash",
                                                                         "customer_id": "hash"}),
                 "core.ghost": TablePick("core.ghost"), "ref.branch": TablePick("ref.branch", where="a;b", row_limit=-1)})
found = " | ".join(bad.problems(meta))
check("a bad selection is explained: unknown columns and tables, hiding what is not copied, a key, a bad filter",
      "unknown column(s) nope" in found and "core.ghost is not in the scan" in found and "phone is hidden but not copied" in found
      and "'blur' is not a way" in found and "customer_id is a key column" in found and "semicolon" in found
      and "negative" in found and Selection().problems(meta) == ["no table is selected"], found)
small = selection.narrow(meta)
check("narrowing the scan keeps only the picked tables and columns, and drops links to what is not copied",
      sorted(t.full_name for t in small.tables) == ["core.account", "core.customer"]
      and [c.name for c in small.table("core.customer").columns] == ["customer_id", "national_id", "full_name", "email"]
      and all(r.from_table in {"core.account", "core.customer"} and r.to_table in {"core.account", "core.customer"}
              for r in small.relationships)
      and meta.table("core.customer").columns[-1].name == "branch_id")
check("a selection is saved as plain data and comes back the same",
      Selection.from_dict(json.loads(json.dumps(selection.to_dict()))) == selection)
check("the picker finds tables by words, schema, kind and column name",
      [t.full_name for t in find_tables(meta, "core acc")] == ["core.account"]
      and {t.full_name for t in find_tables(meta, schemas=["ref"])} == {"ref.branch", "ref.currency"}
      and [t.full_name for t in find_tables(meta, column="national")] == ["core.customer"]
      and find_tables(meta, kinds=["view"]) == [])
check("sensitive-looking columns are found by name, never a key",
      sensitive_columns(customer) == {"national_id": "hash", "email": "shape", "phone": "shape"})

# ---- 3. the staging copy ----------------------------------------------------------------------------
staging, options = make_warehouse(("stg",)), StageOptions()
policy = MaskPolicy(salt="test-salt")
plans = plan_copy(source, selection, meta, options)
check("the dry run counts the rows after the filter and the limit, and lists the picked columns",
      {p.table: p.rows for p in plans} == {"core.customer": 2000, "core.account": 100}
      and plans[0].columns == ["customer_id", "national_id", "full_name", "email"] and plans[0].key_columns == ["customer_id"])
results = copy_tables(source, staging, plans, selection, options, "minibank", policy)
check("both tables are copied and verified", [r.status for r in results] == ["staged", "staged"]
      and all(r.verified for r in results), str([(r.status, r.message) for r in results]))
check("only the picked columns are in the staging table",
      [r[1] for r in rows(staging, "PRAGMA stg.table_info('core_customer')")] == ["customer_id", "national_id", "full_name", "email"])
check("the filter and the limit are applied: 100 active accounts, the first ones by key",
      one(staging, "SELECT COUNT(*) FROM stg.core_account") == 100
      and one(staging, "SELECT COUNT(*) FROM stg.core_account WHERE status <> 'ACTIVE'") == 0
      and one(staging, "SELECT MAX(account_id) FROM stg.core_account")
      == one(source, "SELECT MAX(account_id) FROM (SELECT account_id FROM core.account WHERE status = 'ACTIVE' ORDER BY account_id LIMIT 100)"))
raw = rows(source, "SELECT national_id, email FROM core.customer WHERE customer_id = 1")[0]
hidden = rows(staging, "SELECT national_id, email FROM stg.core_customer WHERE customer_id = 1")[0]
check("hidden columns hold a fingerprint and a shape, never the real value; an empty value stays empty",
      hidden[0].startswith("h:") and raw[0] not in hidden[0] and re.fullmatch(r"[*.@a-z]*", hidden[1] or "")
      and raw[1] != hidden[1] and one(staging, "SELECT COUNT(*) FROM stg.core_customer WHERE email IS NULL")
      == one(source, "SELECT COUNT(*) FROM core.customer WHERE email IS NULL"))
check("the same value always gives the same fingerprint (two rows can still be seen to match)",
      one(staging, "SELECT COUNT(DISTINCT national_id) FROM stg.core_customer")
      == one(source, "SELECT COUNT(DISTINCT national_id) FROM core.customer"))
check("the staging log and the list of what is staged are filled",
      sorted(staged_tables(staging, options)) == ["core.account", "core.customer"])
check("the source was only read", not writes, str(writes[:3]))
only = copy_tables(source, staging, plans, selection, options, "minibank", None)
check("hidden columns without a hiding policy are refused for that table, never copied in clear",
      [r.status for r in only] == ["failed", "staged"] and "no hiding policy" in only[0].message,
      str([(r.status, r.message) for r in only]))
ok, why = write_test(staging, "stg")
check("the write test passes on a database the login may write to", ok and why == "")

# ---- 4. choosing checks per column -------------------------------------------------------------------
checkable = Selection()
for name in ("core.customer", "core.account", "ref.currency"):
    checkable.add(name)
checkable.picks["core.customer"].columns = ["national_id", "email", "full_name", "birth_date"]
checkable.picks["core.customer"].hide = {"national_id": "hash", "email": "shape"}
stg2, opts2 = make_warehouse(("stg",)), StageOptions()
copy_tables(source, stg2, plan_copy(source, checkable, meta, opts2), checkable, opts2, "minibank", policy)
staged2 = staged_tables(stg2, opts2)
small2 = checkable.narrow(meta)
check("the profile is read from the staging copy, not from the source",
      profile_staged(stg2, small2, staged2) == [] and small2.table("core.account").columns[4].profile is not None
      and small2.table("core.customer").columns[0].profile.rows == 2000)
every = suggest_checks(meta)
mine = suggestions_for(small2, checkable)
ids = {s.check.id for s in mine}
check("suggestions fit what was picked: none for tables or columns that are not copied",
      0 < len(mine) < len(every)
      and all(s.check.table in checkable.picks and set(s.check.columns) <= {c.name for c in small2.table(s.check.table).columns}
              for s in mine)
      and not any(s.check.type == "referential" and s.check.params["ref_table"] not in checkable.picks for s in mine))
check("a hidden column keeps only the checks that are still true: a fingerprint is unique, a shape is not",
      "core_customer_national_id_unique" in ids and "core_customer_email_not_null" in ids
      and not any(s.check.table == "core.customer" and s.check.type in ("pattern", "range", "allowed_values")
                  and set(s.check.columns) & {"national_id", "email"} for s in mine))
customer_view = small2.table("core.customer")
ticked = {}
lines = column_rows(customer_view, mine, ticked)
check("one line per column, with what is suggested and whether it is checked",
      [r["column"] for r in lines][:3] == ["(the whole table)", "customer_id", "national_id"]
      and {r["column"]: r["n"] for r in lines}["birth_date"] == 2 and lines[0]["check"] and not lines[1]["check"]
      and lines[1]["suggested"] == "nothing suggested")
for r in lines:
    if r["column"] == "birth_date":
        r["check"] = False
apply_column_rows("core.customer", lines, mine, ticked)
check("unticking a column unticks every check on it, and only on it",
      [i for i, v in ticked.items() if not v] == ["core_customer_birth_date_not_null", "core_customer_birth_date_range"]
      and ticked.get("core_customer_email_not_null", True))
check("tick all or untick all for a table or a kind of check",
      set_ticks(ticked, mine, False, tables=["core.account"]) == sum(1 for s in mine if s.check.table == "core.account")
      and not any(ticked[s.check.id] for s in mine if s.check.table == "core.account")
      and set_ticks(ticked, mine, True, kinds=["row_count"]) >= 1
      and all(ticked[s.check.id] for s in mine if s.check.type == "row_count"))
fresh = {}
unticked = only_columns(mine, fresh, {"core.account": ["status", "balance"]})
check("check only these columns: a check stays when every column it is about is named; the whole-table check stays",
      unticked > 0
      and {s.check.id for s in mine if s.check.table == "core.account" and fresh.get(s.check.id, True)}
      == {s.check.id for s in mine if s.check.table == "core.account"
          and (not s.check.columns or set(s.check.columns) <= {"status", "balance"})}
      and all(fresh.get(s.check.id, True) for s in mine if s.check.table != "core.account"))
results, left_out, used = run_staging_checks(stg2, selected_checks(mine, {}, []), staged2)
check("the picked checks run on the staging copy and give an answer for each of them",
      len(results) == len(mine) and not left_out and all(r.status in ("pass", "fail") for r in results),
      str(left_out))

# ---- 5. transformations by clicking -----------------------------------------------------------------
check("the changes offered depend on the kind of column",
      [c for c, _ in changes_for("text")][:3] == ["trim", "upper", "lower"] and [c for c, _ in changes_for("decimal")]
      == ["default", "round", "abs"] and changes_for("bool") == [] and needs_argument("round") and not needs_argument("trim"))
check("what is typed becomes the argument of a change, or an explanation",
      parse_argument("replace", "N/A -> ") == ["N/A", ""] and parse_argument("map", "M=Male, F = Female") == {"M": "Male", "F": "Female"}
      and parse_argument("round", " 2 ") == 2 and parse_argument("trim", "") is None
      and all(_fails(op, bad) for op, bad in (("replace", "x"), ("map", "a"), ("round", "11"), ("round", "x"), ("default", ""))))
check("the value of an added column: $now, true, a number, a decimal or text",
      [parse_constant(t) for t in ("$now", "TRUE", "7", "2.5", "BANKDEMO")] == ["$now", True, 7, 2.5, "BANKDEMO"])
tt = TableTransform("core.customer")
add_change(tt, "full_name", "trim")
add_change(tt, "full_name", "title")
add_change(tt, "email", "lower")
tt.rename = {"full_name": "customer_name"}
tt.drop = ["phone"]
tt.add = {"source_system": "BANKDEMO", "moved_at": "$now"}
stg3, opts3 = make_warehouse(("stg",)), StageOptions()
everything = Selection()
everything.add("core.customer")
copy_tables(source, stg3, plan_copy(source, everything, meta, opts3), everything, opts3, "minibank", policy)
shown = preview(stg3, "stg.core_customer", tt)
check("the preview shows five rows as they are and as they would move",
      len(shown["before"]) == len(shown["after"]) == 5 and shown["problems"] == []
      and "customer_name" in shown["after"][0] and "full_name" not in shown["after"][0] and "phone" not in shown["after"][0]
      and shown["after"][0]["source_system"] == "BANKDEMO" and shown["before"][0]["customer_id"] == shown["after"][0]["customer_id"]
      and shown["after"][0]["customer_name"] == shown["before"][0]["full_name"].strip().title()
      and shown["lines"][0] == "full_name: trim, title")
bad_tt = TableTransform("core.customer")
add_change(bad_tt, "customer_id", "abs")
add_change(bad_tt, "birth_date", "upper")
broken = preview(stg3, "stg.core_customer", bad_tt)
check("changes that do not fit are explained and nothing is shown after",
      broken["after"] == [] and len(broken["problems"]) == 2 and broken["before"] and "key column" in broken["problems"][0])
text_yaml = transforms_yaml({"core.customer": tt, "core.empty": TableTransform("core.empty")}, "# made on the page")
back = parse_transforms(yaml.safe_load(text_yaml))
check("the changes are written as a YAML file that the mover reads back unchanged (empty tables left out)",
      list(back) == ["core.customer"] and back["core.customer"].columns == tt.columns
      and back["core.customer"].rename == tt.rename and back["core.customer"].drop == tt.drop
      and back["core.customer"].add == tt.add and text_yaml.startswith("# made on the page"), text_yaml)
add_change(tt, "email", "round", 2)
remove_change(tt, "email", 1)
remove_change(tt, "email", 0)
check("a change can be removed, and a column with no change left is forgotten",
      "email" not in tt.columns and [c for c, _ in tt.columns["full_name"]] == ["trim", "title"]
      and change_text("round", 2) == "round 2" and change_text("trim", None) == "trim")
check("the staged kinds are text, number and date families", kinds_of_staged(stg3, "stg.core_customer")["birth_date"] == "date"
      and kinds_of_staged(stg3, "stg.core_customer")["customer_id"] == "int")

# ---- 6. the job file and the run -----------------------------------------------------------------------
FILES = tempfile.TemporaryDirectory()


def shared(*schemas):
    """A SQLite database in files with the schemas attached (files, not memory: a read and a write use two connections)."""
    engine = create_engine(f"sqlite:///{FILES.name}/main{len(os.listdir(FILES.name))}.db")

    @event.listens_for(engine, "connect")
    def attach(dbapi_connection, _):
        for schema in schemas:
            dbapi_connection.execute(f"ATTACH DATABASE '{FILES.name}/{id(engine)}_{schema}.db' AS {schema}")

    return engine


def make_job(**changes):
    job = Job(name="bankdemo_to_dwh",
              source={"kind": "mssql", "host": "src", "port": 1433, "database": "BankDemo", "user": "reader",
                      "password_env": "DQ_SRC"},
              staging={"kind": "postgresql", "host": "stg", "port": 5432, "database": "dwh", "user": "loader",
                       "password_env": "DQ_STG"})
    for name in ("core.customer", "core.account", "core.transaction", "ref.currency"):
        job.selection.add(name)
    job.selection.picks["core.customer"].hide = {"national_id": "hash"}
    job.checks = load_checks("src/checks/packs/bankdemo.yml")
    for key, value in changes.items():
        setattr(job, key, value)
    return job


ENV = {"DQ_SRC": SECRET, "DQ_STG": "other" + SECRET, "DQ_WH": "third" + SECRET}


def run(job, env=ENV, dry_run=False, **engines):
    """run_job with the engines of the test instead of real servers: a host name picks the engine."""
    log = []
    real = runner.connect
    runner.connect = lambda c: (engines[c.host], "") if c.host in engines else (None, "Cannot reach the server.")
    try:
        return run_job(make_job() if job is None else job, env, dry_run, say=log.append), log
    finally:
        runner.connect = real


job = make_job()
check("a job has no problems when it is complete", job.problems() == [], str(job.problems()))
text_job = job.to_yaml()
check("a job file holds no password, and only the name of the setting that holds it",
      SECRET not in text_job and "password_env: DQ_SRC" in text_job
      and not re.search(r"\bpassword\s*:", text_job.split("\n", 1)[1]))
back = Job.from_yaml(text_job)
check("a job comes back from its file the same: selection, checks, schemas, move options",
      back.selection == job.selection and back.checks == job.checks and back.schemas == job.schemas
      and back.move == job.move and back.source == job.source and back.warehouse == "same" and back.problems() == [])
with_t = make_job()
with_t.transforms = {"core.customer": tt}
check("transformations are saved in the job and come back",
      Job.from_yaml(with_t.to_yaml()).transforms["core.customer"].rename == {"full_name": "customer_name"})
broken = make_job(name="bad name!", warehouse={"kind": "oracle", "host": "w", "port": 1521, "database": "X", "user": "u",
                                               "password": "secret"},
                  schemas={"staging": "stg", "clean": "stg", "reject": "r", "log": "l", "extra": "x"},
                  move={"scope": "some"})
broken.transforms = {"core.loan": TableTransform("core.loan")}
found = " | ".join(broken.problems())
check("the problems of a job are said in words: name, a password in the file, schemas, scope, a transformation of a table that is not selected",
      "job name" in found and "never holds a password" in found and "password_env is missing" in found
      and "unknown name(s) extra" in found and "scope" in found and "core.loan is not one of the selected" in found, found)
same_names = make_job(schemas={"staging": "curated", "clean": "curated", "reject": "r", "log": "l"})
check("the staging schema needs a name of its own when staging and the warehouse are one database, not otherwise",
      any("name of its own" in p for p in same_names.problems())
      and not any("name of its own" in p for p in make_job(schemas={"staging": "curated", "clean": "curated", "reject": "r", "log": "l"},
                                                           warehouse={"preset": "warehouse_local"}).problems()))
check("a file that is not a job is explained",
      all(_job_fails(t) for t in ("- a\n- b", "{{{", "job: x\nversion: 9", "job: x\nchecks:\n  - {id: a, type: nope}")))

source, writes = make_source()
staging = shared("stg", "curated", "curated_reject", "dq_load")
report, log = run(None, src=source, stg=staging)
text_log = "\n".join(log)
check("the whole flow runs: connect, scan, copy, check, move, prove, and says the job is done",
      report.ok and report.summary.startswith("JOB DONE") and len(report.steps) == 8, text_log[-600:])
check("the numbers are those of Phase 9 and Phase 11: 85 customers, 24 accounts and 467 transactions rejected",
      {r["table"]: r["rejected"] for r in report.tables["move plan"]}
      == {"core.customer": 85, "core.account": 24, "core.transaction": 467, "ref.currency": 0}
      and one(staging, "SELECT COUNT(*) FROM curated.core_customer") == 1915
      and one(staging, "SELECT COUNT(*) FROM curated_reject.core_transaction") == 467)
check("the hidden column is hidden all the way: in staging and in the final table",
      one(staging, "SELECT COUNT(*) FROM stg.core_customer WHERE national_id NOT LIKE 'h:%'") == 0
      and one(staging, "SELECT COUNT(*) FROM curated.core_customer WHERE national_id NOT LIKE 'h:%'") == 0)
check("no password is in the log of the run", SECRET not in text_log and ENV["DQ_STG"] not in text_log)
check("the source was only read", not writes, str(writes[:3]))

dry_source = make_source()[0]
dry_staging = shared("stg", "curated", "curated_reject", "dq_load")
dry, dry_log = run(None, dry_run=True, src=dry_source, stg=dry_staging)
check("a dry run writes nothing: no staging table, no final table",
      dry.ok and len(dry.steps) == 4 and rows(dry_staging, "SELECT name FROM stg.sqlite_master") == []
      and rows(dry_staging, "SELECT name FROM curated.sqlite_master") == [] and "dry run" in dry_log[-1])

other_source = make_source()[0]
other_staging = shared("stg", "curated", "curated_reject", "dq_load")
warehouse = shared("curated", "curated_reject", "dq_load")
split = make_job(warehouse={"kind": "oracle", "host": "wh", "port": 1521, "database": "FREEPDB1", "user": "dwh",
                            "password_env": "DQ_WH"})
split.transforms = {"core.customer": tt}
split.move = {**split.move, "scope": "all"}
part, part_log = run(split, src=other_source, stg=other_staging, wh=warehouse)
check("staging and the warehouse can be two databases, with scope all and a transformation on the way",
      part.ok and one(warehouse, "SELECT COUNT(*) FROM curated.core_customer") == 2000
      and one(warehouse, "SELECT COUNT(*) FROM curated.core_customer WHERE dq_reject_reason IS NOT NULL") == 85
      and rows(other_staging, "SELECT name FROM curated.sqlite_master") == []
      and "customer_name" in [r[1] for r in rows(warehouse, "PRAGMA curated.table_info('core_customer')")], "\n".join(part_log[-8:]))

lost, lost_log = run(None, {"DQ_SRC": SECRET}, src=make_source()[0], stg=shared("stg"))
check("a missing password setting stops the job at the connection, naming the setting and no password",
      not lost.ok and lost.steps[-1].name == "2. Connect" and "DQ_STG" in lost.steps[-1].lines[-1]
      and SECRET not in "\n".join(lost_log))
down, down_log = run(None, src=make_source()[0])
check("a server that cannot be reached stops the job there, in words", not down.ok and "Cannot reach" in down_log[-1])
ghost = make_job()
ghost.selection.add("core.ghost")
wrong, wrong_log = run(ghost, src=make_source()[0], stg=shared("stg"))
check("a selection that does not fit the source stops the job before anything is copied",
      not wrong.ok and wrong.steps[-1].name == "3. Scan the source" and "core.ghost is not in the scan" in wrong_log[-1])
partial = make_job()
partial.selection.picks["core.loan"] = TablePick("core.loan", where="no_such_column = 1")
part2_staging = shared("stg", "curated", "curated_reject", "dq_load")
part2, part2_log = run(partial, src=make_source()[0], stg=part2_staging)
check("one table that cannot be copied does not stop the others, but the job says it is not done",
      not part2.ok and part2.summary.startswith("JOB NOT DONE") and "4. Copy to staging" in part2.summary
      and one(part2_staging, "SELECT COUNT(*) FROM curated.core_customer") == 1915)

passed = sum(done)
print(f"\n{passed} of {len(done)} passed")
sys.exit(0 if passed == len(done) else 1)
