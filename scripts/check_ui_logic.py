"""Self-test for the web page's logic (connection form, selection, manual checks, results).

It needs no browser, no SQL Server and no Streamlit server.
Usage: python -m scripts.check_ui_logic
"""
import os
import tempfile

from sqlalchemy import create_engine

from src.checks.definition import load_checks, validate
from src.checks.runner import CheckResult, run_checks
from src.checks.sample_db import make_minibank
from src.checks.suggest import suggest_checks
from src.inspector.scan import scan
from src.results.masking import MaskPolicy
from src.ui.connection import (KINDS, ConnectionSettings, build_engine, environment_available, friendly_error,
                               settings_from_environment, test_connection)
from src.ui.logic import (BUILDER, CHECK_LABELS, apply_threshold, build_manual_check, checks_yaml,
                          columns_overview, make_id, masked_sample, parse_bound, parse_list, results_rows,
                          selected_checks, selection_rows, short_type, suggestion_rows, tables_overview)

results = []


def check(label, ok):
    results.append((label, bool(ok)))


# ---- 1. the connection form
good = ConnectionSettings("mssql", 1433, "BankDemo", "dq_reader", "p@ss!word#1")
check("complete settings have no problems", good.problems() == [])
check("an empty form lists the four missing fields (the port has a default)", len(ConnectionSettings().problems()) == 4)
check("a bad port is reported", any("port" in p for p in ConnectionSettings("h", 0, "d", "u", "p").problems()))
check("the label never contains the password", "p@ss" not in good.label and "dq_reader@mssql:1433/BankDemo" == good.label)
check("the password is not in repr()", "p@ss" not in repr(good))
url = good.url()
check("special characters in the password are kept safely", url.password == "p@ss!word#1")
check("the printed URL hides the password", "p@ss" not in url.render_as_string(hide_password=True))
check("the URL asks for the ODBC 18 driver and a trusted certificate",
      url.query["driver"] == "ODBC Driver 18 for SQL Server" and url.query["TrustServerCertificate"] == "yes")
check("not trusting the certificate is passed on",
      ConnectionSettings("h", 1, "d", "u", "p", trust_server_certificate=False).url().query["TrustServerCertificate"] == "no")
try:
    build_engine(ConnectionSettings())
    refused = False
except ValueError:
    refused = True
check("an incomplete form is refused before any connection is tried", refused)
check("an unknown database type is refused",
      any("unknown database type" in p for p in ConnectionSettings("h", 1, "d", "u", "p", kind="db2").problems()))
check("three database types are offered", list(KINDS.values()) == ["mssql", "postgresql", "oracle"])
pg = ConnectionSettings("pg", 5432, "bankdemo", "dq_reader", "p@ss!word#1", kind="postgresql")
check("PostgreSQL: the URL has the right driver, port and database, and keeps the password safely",
      pg.problems() == [] and pg.url().drivername == "postgresql+psycopg2" and pg.url().port == 5432
      and pg.url().database == "bankdemo" and pg.url().password == "p@ss!word#1")
ora = ConnectionSettings("oracle", 1521, "FREEPDB1", "dq_reader", "p@ss!word#1", kind="oracle")
check("Oracle: the database box is the service name, passed as service_name (no database in the URL)",
      ora.problems() == [] and ora.url().drivername == "oracle+oracledb"
      and ora.url().query["service_name"] == "FREEPDB1" and ora.url().database is None)
check("Oracle: an empty service name is called by its name",
      any("service name" in p for p in ConnectionSettings("h", 1, "", "u", "p", kind="oracle").problems()))
check("no label or repr shows a password, whatever the database", all("p@ss" not in x.label + repr(x) for x in (pg, ora)))
engines_ok = []
for each in (pg, ora):
    try:                               # needs the driver of that database (installed in the app container)
        engines_ok.append(build_engine(each).dialect.name == each.kind)
    except ImportError:
        engines_ok.append(True)
check("a complete form builds an engine for PostgreSQL and for Oracle", all(engines_ok))

for text, expect in [("Login failed for user 'x'. (18456)", "user name or password"),
                     ("Cannot open database \"x\" requested by the login", "may not open that database"),
                     ("TCP Provider: Timeout error [258]", "Cannot reach the server"),
                     ("SSL Provider: certificate verify failed", "certificate"),
                     ("Data source name not found and no default driver specified", "driver is missing")]:
    check(f"error '{text[:28]}...' is explained in plain words", expect in friendly_error(Exception(text)))
check("a password inside an error message is blanked",
      "secret123" not in friendly_error(Exception("odd failure for secret123 here"), "secret123"))

ok, why = test_connection(make_minibank())
check("test_connection says yes for a working engine", ok and why == "")
try:                                   # a real SQL Server engine needs the ODBC library
    engine_ok = build_engine(good).url.host == "mssql"
except ImportError:                    # not installed where this test runs (for example a bare laptop)
    engine_ok = True
check("a complete form builds an engine for that server", engine_ok)
broken = create_engine("sqlite:////no_such_folder/none.db")
bad_ok, bad_why = test_connection(broken)
check("test_connection says no, with a reason, when the database cannot be reached", not bad_ok and bad_why != "")

saved = {k: os.environ.pop(k, None) for k in ("MSSQL_HOST", "MSSQL_DB", "MSSQL_READER_USER", "MSSQL_READER_PASSWORD",
                                              "MSSQL_WRITER_USER", "MSSQL_WRITER_PASSWORD", "MSSQL_PORT")}
check("no demo settings: not available", not environment_available())
try:
    settings_from_environment()
    raised = False
except ValueError as exc:
    raised = "MSSQL_HOST" in str(exc)
check("missing demo settings are named", raised)
os.environ.update(MSSQL_HOST="mssql", MSSQL_DB="BankDemo", MSSQL_READER_USER="dq_reader", MSSQL_READER_PASSWORD="r1",
                  MSSQL_WRITER_USER="dq_writer", MSSQL_WRITER_PASSWORD="w1")
demo, demo_w = settings_from_environment(), settings_from_environment(writer=True)
check("demo settings come from the environment", environment_available() and demo.user == "dq_reader"
      and demo_w.user == "dq_writer" and demo.port == 1433 and demo.database == "BankDemo")
for k, v in saved.items():
    os.environ.pop(k, None)
    if v is not None:
        os.environ[k] = v

for message, expect in [('FATAL:  password authentication failed for user "dq_reader"', "user name or password"),
                        ("ORA-01017: invalid username/password; logon denied", "user name or password"),
                        ("ORA-28000: the account is locked", "locked"),
                        ('DPY-6001: cannot connect to database. Service "X" is not registered with the listener', "service name"),
                        ('FATAL:  database "nope" does not exist', "may not open that database"),
                        ('could not translate host name "nohost" to address: Name or service not known', "Cannot reach"),
                        ("DPY-6005: cannot connect to database. Connection refused", "Cannot reach")]:
    check(f"error '{message[:28]}...' is explained in plain words", expect in friendly_error(Exception(message)))

other = ("PG_HOST", "PG_DB", "PG_PORT", "PG_READER_USER", "PG_READER_PASSWORD", "PG_WRITER_USER", "PG_WRITER_PASSWORD",
         "ORACLE_HOST", "ORACLE_SERVICE", "ORACLE_PORT", "ORACLE_READER_USER", "ORACLE_READER_PASSWORD",
         "ORACLE_WRITER_USER", "ORACLE_WRITER_PASSWORD")
saved = {k: os.environ.pop(k, None) for k in other}
check("no PostgreSQL or Oracle demo settings: not available",
      not environment_available("postgresql") and not environment_available("oracle"))
try:
    settings_from_environment(kind="oracle")
    raised = False
except ValueError as exc:
    raised = "ORACLE_HOST" in str(exc) and "ORACLE_SERVICE" in str(exc)
check("missing Oracle demo settings are named", raised)
os.environ.update(PG_HOST="pg", PG_DB="bankdemo", PG_READER_USER="dq_reader", PG_READER_PASSWORD="r2",
                  PG_WRITER_USER="dq_writer", PG_WRITER_PASSWORD="w2",
                  ORACLE_HOST="ora", ORACLE_SERVICE="FREEPDB1", ORACLE_READER_USER="dq_reader",
                  ORACLE_READER_PASSWORD="r3", ORACLE_WRITER_USER="dq", ORACLE_WRITER_PASSWORD="w3")
pg_demo, pg_w = settings_from_environment(kind="postgresql"), settings_from_environment(writer=True, kind="postgresql")
ora_demo, ora_w = settings_from_environment(kind="oracle"), settings_from_environment(writer=True, kind="oracle")
check("PostgreSQL demo settings: database bankdemo, port 5432, the dq_writer login",
      environment_available("postgresql") and (pg_demo.database, pg_demo.port, pg_w.user, pg_demo.kind) == ("bankdemo", 5432, "dq_writer", "postgresql"))
check("Oracle demo settings: service FREEPDB1, port 1521, the DQ writer user",
      environment_available("oracle") and (ora_demo.database, ora_demo.port, ora_w.user, ora_demo.kind) == ("FREEPDB1", 1521, "dq", "oracle"))
for k in other:
    os.environ.pop(k, None)
    if saved[k] is not None:
        os.environ[k] = saved[k]

# ---- 2. showing the scan
engine = make_minibank()
meta = scan(engine, "mini", profile=True)
check("short_type drops the collation", short_type('varchar(100) collate "SQL_Latin1_General_CP1_CI_AS"') == "varchar(100)"
      and short_type("INTEGER") == "INTEGER" and short_type("") == "")
rows = tables_overview(meta)
check("tables overview lists every table with counts", len(rows) == len(meta.tables) and all("columns" in r for r in rows))
cols = columns_overview(meta.table("core.customer"))
check("columns overview shows type, key and empty %",
      {"column", "type", "key", "empty %"} <= set(cols[0]) and cols[0]["key"] == "PK"
      and next(c for c in cols if c["column"] == "email")["empty %"] == 2.0)

# ---- 3. suggestions and the selection
sug = suggest_checks(meta)
rows = suggestion_rows(sug, {})
check("every suggestion starts ticked", all(r["use"] for r in rows) and len(rows) == len(sug))
check("every suggestion shows its reason", all(r["why"] for r in rows))
check("every check type has a plain-words label", set(CHECK_LABELS) == set(BUILDER))
one = sug[0].check.id
check("unticking removes a suggestion from the selection",
      len(selected_checks(sug, {one: False}, [])) == len(sug) - 1 and all(c.id != one for c in selected_checks(sug, {one: False}, [])))

taken = {s.check.id for s in sug}
mine, problems = build_manual_check("range", "core.account", ["balance"], {"min": "0", "max": ""}, "error", 1.5,
                                    "", taken, numeric=True)
check("a hand-built range check is valid", mine is not None and problems == [] and not validate(mine))
check("an empty bound is left out, a number becomes a number", mine.params == {"min": 0})
check("the id is unique and says it was built by hand", mine.id.startswith("manual_") and mine.id not in taken)
check("a description is written when you give none", "balance" in mine.description)
check("severity and tolerated % are kept", mine.severity == "error" and mine.threshold_pct == 1.5)

same_thing = [s.check for s in sug if s.check.type == "range" and s.check.columns == ["balance"]]
chosen = selected_checks(sug, {}, [mine])
check("your check replaces the suggestion about the same thing",
      same_thing and all(c.id != same_thing[0].id for c in chosen) and mine in chosen)

bad, problems = build_manual_check("pattern", "core.customer", ["email"], {"like": ""}, "warning", 0, "", set())
check("a missing parameter is reported, not accepted", bad is None and any("like" in p for p in problems))
bad, problems = build_manual_check("row_count", "core.customer", [], {"min": "abc"}, "warning", 0, "", set())
check("a non-number row count is reported", bad is None and any("whole number" in p for p in problems))
bad, problems = build_manual_check("custom_sql", "", [], {"sql": "DROP TABLE x"}, "warning", 0, "", set())
check("custom SQL that is not a SELECT is refused", bad is None and any("SELECT" in p for p in problems))
bad, problems = build_manual_check("column_compare", "core.loan", ["end_date"], {"op": ">="}, "warning", 0, "", set())
check("column_compare needs two columns", bad is None and any("column" in p for p in problems))
vals, _ = build_manual_check("allowed_values", "core.account", ["status"], {"values": " ACTIVE , DORMANT,, CLOSED "},
                             "warning", 0, "", set())
check("a comma list is cleaned up", vals.params["values"] == ["ACTIVE", "DORMANT", "CLOSED"])
nums, _ = build_manual_check("forbidden_values", "core.account", ["balance"], {"values": "0, -1, x"}, "warning", 0, "",
                             set(), numeric=True)
check("numbers in a list become numbers on number columns", nums.params["values"] == [0, -1, "x"])
check("parse_bound understands now, numbers and dates",
      [parse_bound(x) for x in ("", "now", "TODAY", "5", "2.5", "2020-01-01")] == [None, "now", "today", 5, 2.5, "2020-01-01"])
check("make_id avoids ids already used",
      make_id("core.account", ["balance"], "range", {"manual_core_account_balance_range"}).endswith("_2"))
check("parse_list on empty text is empty", parse_list("") == [] and parse_list(" , ") == [])
dated, _ = build_manual_check("range", "core.customer", ["birth_date"], {"max": "now"}, "error", 0, "", set())
check("'now' is accepted as a bound", dated is not None and dated.params == {"max": "now"})
sql_check, problems = build_manual_check("custom_sql", "", [], {"sql": "SELECT * FROM core.account WHERE balance < 0"},
                                         "warning", 0, "", set())
check("a custom SQL check needs no table", sql_check is not None and sql_check.table == "")

check("selection rows say where each check came from",
      {r["source"] for r in selection_rows(chosen, [mine])} == {"suggested", "built by you"})
check("a tolerance is added only to checks without their own limit",
      [c.threshold_pct for c in apply_threshold([mine, sug[0].check], 5)] == [1.5, 5.0])

text = checks_yaml(sug, {}, [mine, sql_check])
with tempfile.TemporaryDirectory() as folder:
    path = os.path.join(folder, "pack.yml")
    open(path, "w", encoding="utf-8").write(text)
    back = load_checks(path)
check("the selection written as YAML loads back unchanged", [c.id for c in back] == [c.id for c in selected_checks(sug, {}, [mine, sql_check])])
check("the YAML keeps the reasons as comments", "# why (name)" in text and "added by hand" in text)
check("the YAML keeps a custom SQL check", any(c.type == "custom_sql" for c in back))

# ---- 4. results
ran = run_checks(engine, [s.check for s in sug], meta)
table = results_rows(ran)
check("results list failures first", table[0]["status"] == "FAIL" and table[-1]["status"] in ("PASS", "SKIPPED"))
check("results show counts and percentages", {"failed rows", "failed %", "allowed %"} <= set(table[0]))
failing = next(r for r in ran if r.status == "fail" and "national" in r.check_id)
policy = MaskPolicy(salt="test-salt")
columns, hidden = masked_sample(failing, policy)
check("the screen sample hides national ids", all(str(r[columns.index("national_id")]).startswith("h:") for r in hidden))
columns, real = masked_sample(failing, None)
check("real values only when asked for", not str(real[0][columns.index("national_id")]).startswith("h:"))
check("masking does not change the result itself", not str(failing.sample_rows[0][columns.index("national_id")]).startswith("h:"))
empty = CheckResult("x", "not_null", "core.customer", ["email"], "warning", "", "pass")
check("a result with no sample shows no rows", masked_sample(empty, policy) == ([], []))

print()
for label, ok in results:
    print(f"{'ok  ' if ok else 'FAIL'} {label}")
print(f"\n{sum(ok for _, ok in results)} of {len(results)} passed")
raise SystemExit(0 if all(ok for _, ok in results) else 1)
