"""Self-test of the warehouse loader. It needs no database server: the source is the SQLite copy of BankDemo
and the warehouse is an empty SQLite database with the schemas clean, reject and dq_load attached.

Usage: python -m scripts.check_warehouse

 1. which checks can reject a row, and which tables are offered
 2. the dry run: counts per table, checked against the answer key and against plain SQL
 3. rows that refer to a rejected parent are rejected too (cascade), and without it the warehouse holds orphans
 4. the load: clean + rejected = read, no row in both, the log, and the same checks run on the warehouse give 0
 5. loading again: 'replace' gives the same result, 'add' writes only what is new
 6. the reject tables: reasons, values, and the option to leave them out
 7. safety: a table with too many rejects, a table without a primary key, table-level checks, severities
 8. hiding sensitive values, binary columns, and the SQL written for SQL Server and PostgreSQL
 9. the targets: missing settings, the Azure URL, no password in any label
"""
from __future__ import annotations

import os
import sys
from dataclasses import replace

from sqlalchemy import text
from sqlalchemy.schema import CreateTable

from src.checks.definition import CheckDef, load_checks
from src.checks.sample_db import make_minibank
from src.results.masking import MaskPolicy
from src.warehouse import targets
from src.warehouse.loader import (CHUNK, MODES, ROW_TYPES, Options, build_tables, default_tables, load_tables,
                                  plan_load, plan_rows, read_source, result_rows, verify_warehouse)
from src.warehouse.sample_target import make_warehouse

PACK = "src/checks/packs/bankdemo.yml"
done = []


def check(label, ok, detail=""):
    done.append(bool(ok))
    print(f"{'ok  ' if ok else 'FAIL'} {label}" + (f"\n       {detail}" if detail and not ok else ""))


def one(engine, sql, **params):
    with engine.connect() as conn:
        return conn.execute(text(sql), params).scalar_one()


def rows(engine, sql):
    with engine.connect() as conn:
        return conn.execute(text(sql)).all()


class Meta:                                     # the part of a scan that default_tables reads
    def __init__(self, names):
        self.tables = [type("T", (), {"full_name": n, "kind": "table"}) for n in names]


def fresh(options=None, tables=None, checks=None, source=None, hide=False):
    """(source, warehouse, checks, options, plans, results) after a complete load."""
    source = source or make_minibank()
    warehouse = make_warehouse()
    checks = checks or load_checks(PACK)
    options = options or Options()
    policy = MaskPolicy(salt="test-salt") if hide else None
    tables = tables or default_tables(Meta(["core.customer", "core.account", "core.transaction", "core.loan",
                                            "ref.branch", "ref.currency"]), checks)
    plans = plan_load(source, checks, tables, options, policy)
    results = load_tables(source, warehouse, plans, options, policy, "minibank")
    return source, warehouse, checks, options, plans, results


checks_all = load_checks(PACK)
ALL = ["core.customer", "core.account", "core.transaction", "core.loan", "ref.branch", "ref.currency"]

# ---- 1. what can reject a row
check("eight check types look at rows; row_count, column_type and custom_sql do not",
      set(ROW_TYPES) == {"not_null", "unique", "pattern", "allowed_values", "forbidden_values", "range",
                         "referential", "column_compare"})
tables = default_tables(Meta(ALL), checks_all)
check("the tables offered are the ones with checks, plus the table a check refers to (ref.currency)",
      tables == ["core.account", "core.customer", "core.loan", "core.transaction", "ref.currency"], str(tables))
check("bad options are named: a mode, a limit over 100, two schemas with the same name",
      len(Options(mode="x", max_reject_pct=150, clean_schema="a", reject_schema="a").problems()) == 3
      and Options().problems() == [])

# ---- 2. the dry run
source = make_minibank()
off = Options(cascade=False)
plans = {p.table: p for p in plan_load(source, checks_all, ALL, off)}
key = dict(rows(source, "SELECT check_name, expected_count FROM lab.answer_key"))
check("the dry run counts the rows of every table (2000, 3000, 20000, 800, 5, 4)",
      [plans[t].total for t in ALL] == [2000, 3000, 20000, 800, 5, 4], str([plans[t].total for t in ALL]))
account = one(source, """SELECT COUNT(*) FROM core.account WHERE currency_code NOT IN (SELECT currency_code FROM ref.currency)
                         OR status NOT IN ('ACTIVE', 'DORMANT', 'CLOSED') OR balance < 0""")
check(f"core.account: the rejected rows ({plans['core.account'].rejected}) equal what plain SQL finds ({account})",
      plans["core.account"].rejected == account == 24)
loan = key["orphan_customer_id"] + key["end_before_start"]
check(f"core.loan: the rejected rows ({plans['core.loan'].rejected}) equal the two planted defects of the answer key ({loan})",
      plans["core.loan"].rejected == loan == 12)
check("tables without a check have no rejects, and every plan is movable",
      plans["ref.branch"].rejected == 0 and plans["ref.currency"].rejected == 0 and all(p.movable for p in plans.values()))
check("a row that breaks two checks is rejected once, with both names as the reason",
      any(len(v) > 1 for v in plans["core.customer"].rejected_keys.values())
      and plans["core.customer"].rejected < sum(len(v) for v in plans["core.customer"].rejected_keys.values()))
by_name = {r["table"]: r for r in plan_rows(list(plans.values()))}
check("the plan rows say clean + rejected = rows for every table",
      all(r["clean"] + r["rejected"] == r["rows"] for r in by_name.values()))

# ---- 3. the cascade
on = {p.table: p for p in plan_load(source, checks_all, ALL, Options(cascade=True))}
check("with the cascade, the rows that refer to a rejected customer or account are rejected as well "
      "(loan 12 -> 46, transaction 307 -> 467)",
      (on["core.loan"].rejected, on["core.transaction"].rejected) == (46, 467), str((on["core.loan"].rejected,
                                                                                       on["core.transaction"].rejected)))
reasons = {r for v in on["core.loan"].rejected_keys.values() for r in v}
check("their reason says which parent was rejected", "parent rejected: core.customer" in reasons, str(reasons))
check("customers and accounts do not change, they have no rejected parent",
      (on["core.customer"].rejected, on["core.account"].rejected) == (85, 24))

# ---- 4. the load
_, wh, _, opts, plans4, res4 = fresh(source=source)
by = {r.table: r for r in res4}
check("every table loaded and verified (the count in the warehouse is what was written)",
      all(r.status == "loaded" and r.verified for r in res4), str([(r.table, r.status, r.message) for r in res4]))
check("clean + rejected = rows read, for every table",
      all(r.loaded_rows + r.skipped_existing + r.rejected_rows == r.source_rows for r in res4))
check("the clean rows are in the warehouse: customers 1915, accounts 2976, transactions 19533, loans 754",
      [by[t].target_rows for t in ("core.customer", "core.account", "core.transaction", "core.loan")]
      == [1915, 2976, 19533, 754])
check("no row is both clean and rejected (customer keys)",
      one(wh, "SELECT COUNT(*) FROM clean.core_customer c JOIN reject.core_customer r ON r.customer_id = c.customer_id") == 0)
check("the reject table holds exactly the rejected rows",
      one(wh, "SELECT COUNT(*) FROM reject.core_transaction") == 467
      and one(wh, "SELECT COUNT(*) FROM reject.core_loan") == 46)
proof = verify_warehouse(wh, plans4, res4, opts)
check(f"the same {len(proof)} row-level checks run on the warehouse: 0 failing rows, none in error",
      proof and all(p["failing rows"] == 0 and p["status"] == "pass" for p in proof),
      str([(p["check"], p["failing rows"], p["status"]) for p in proof if p["failing rows"] or p["status"] != "pass"]))
_, wh_off, _, opts_off, plans_off, res_off = fresh(options=Options(cascade=False), source=source)
orphans = {p["check"]: p["failing rows"] for p in verify_warehouse(wh_off, plans_off, res_off, opts_off)
           if p["failing rows"]}
check("without the cascade the warehouse holds orphans: 160 transactions and 34 loans point at rejected rows",
      orphans == {"orphan_account_id": 160, "orphan_customer_id": 34}, str(orphans))
log = rows(wh, "SELECT source_table, status, loaded_rows, rejected_rows, mode FROM dq_load.load_log ORDER BY source_table")
check("the log has one line per table with the counts", len(log) == 5 and ("core.loan", "loaded", 754, 46, "replace") in log,
      str(log))
check("the log lines of one load share a load id",
      one(wh, "SELECT COUNT(DISTINCT load_id) FROM dq_load.load_log") == 1)

# ---- 5. loading again
before = {t: one(wh, f"SELECT COUNT(*) FROM clean.{t.replace('.', '_')}") for t in ALL if t not in ("ref.branch",)}
again = load_tables(source, wh, plans4, opts, None, "minibank")
check("'replace' again gives the same rows, no duplicates",
      {r.table: r.target_rows for r in again} == {t: before[t] for t in before if t in by}
      and all(r.verified for r in again))
add = Options(mode="add")
plans_add = plan_load(source, checks_all, tables, add)
res_add = load_tables(source, wh, plans_add, add, None, "minibank")
check("'add' on a full warehouse writes nothing and says how many were already there (1915 customers)",
      all(r.loaded_rows == 0 and r.verified for r in res_add)
      and {r.table: r.skipped_existing for r in res_add}["core.customer"] == 1915)
with source.begin() as conn:
    conn.execute(text("INSERT INTO core.customer (customer_id, national_id, full_name, email, phone, birth_date, branch_id) "
                      "VALUES (900001, '29901011234567', 'New Clean', 'new.clean@example.com', '01000000001', '1990-01-01', 1)"))
    conn.execute(text("INSERT INTO core.customer (customer_id, national_id, full_name, email, phone, birth_date, branch_id) "
                      "VALUES (900002, '29901011234568', 'New Bad', NULL, '01000000002', '1990-01-01', 1)"))
plans_new = plan_load(source, checks_all, ["core.customer"], add)
res_new = load_tables(source, wh, plans_new, add, None, "minibank")[0]
check("after two new customers (one clean, one with no email) 'add' writes 1 and rejects 1",
      (res_new.loaded_rows, res_new.skipped_existing, res_new.rejected_rows, res_new.target_rows) == (1, 1915, 86, 1916),
      str(res_new))
check("the reject table shows the latest rejected rows (86), the old and the new",
      one(wh, "SELECT COUNT(*) FROM reject.core_customer") == 86)
res_new2 = load_tables(source, wh, plans_new, add, None, "minibank")[0]
check("'add' once more writes nothing", (res_new2.loaded_rows, res_new2.target_rows) == (0, 1916))

# ---- 6. the reject tables
src6, wh6, _, _, _, _ = fresh()
reason_counts = dict(rows(wh6, "SELECT reject_reason, COUNT(*) FROM reject.core_customer GROUP BY 1"))
check("the reason of a rejected customer lists the checks it broke, for example 'null_email, duplicate_national_id'",
      reason_counts.get("null_email, duplicate_national_id") == 10 and reason_counts.get("null_email") == 20,
      str(reason_counts))
check("a rejected row keeps its original values (the null email stays null) and has a time",
      one(wh6, "SELECT COUNT(*) FROM reject.core_customer WHERE reject_reason = 'null_email' AND email IS NULL "
               "AND rejected_at IS NOT NULL") == 20)
no_rejects = fresh(options=Options(copy_rejects=False))
check("with copy_rejects off there is no reject table, and the clean rows are the same",
      "core_customer" not in str(rows(no_rejects[1], "SELECT name FROM reject.sqlite_master"))
      and one(no_rejects[1], "SELECT COUNT(*) FROM clean.core_customer") == 1915)

# ---- 7. safety
strict = {p.table: p for p in plan_load(source, checks_all, ALL, Options(max_reject_pct=1.0))}
check("a table with more rejects than the limit is not moved (customers 4.25% > 1%; accounts 0.8% are moved)",
      not strict["core.customer"].movable and "more than the limit" in strict["core.customer"].problem
      and strict["core.account"].movable)
blocked = fresh(options=Options(max_reject_pct=1.0))
blocked_by = {r.table: r for r in blocked[5]}
check("a table that is not moved is not touched: status skipped, no table in the warehouse",
      blocked_by["core.customer"].status == "skipped" and one(blocked[1], "SELECT COUNT(*) FROM clean.sqlite_master "
                                                              "WHERE name = 'core_customer'") == 0)
with source.begin() as conn:
    conn.execute(text("CREATE TABLE core.keyless (a INTEGER, b TEXT)"))
    conn.execute(text("INSERT INTO core.keyless VALUES (1, NULL), (2, 'x')"))
keyless = CheckDef(id="keyless_b", type="not_null", table="core.keyless", columns=["b"], severity="error")
plan_k = plan_load(source, [*checks_all, keyless], ["core.keyless"], Options())[0]
check("a table with checks but no primary key is not moved, and the reason says why",
      not plan_k.movable and "no primary key" in plan_k.problem, plan_k.problem)
plan_k2 = plan_load(source, [], ["core.keyless"], Options())[0]
check("a table with no check needs no key: it moves whole (2 rows)", plan_k2.movable and plan_k2.clean == 2)
ignored = dict(plans["core.customer"].ignored)
check("table-level checks are listed as not used (customer_has_rows) and never reject a row",
      "customer_has_rows" in ignored and "whole table" in ignored["customer_has_rows"])
only_errors = {p.table: p for p in plan_load(source, checks_all, ALL, Options(severities=("error",), cascade=False))}
check("with severity 'error' only, warning checks are listed as not used and fewer customers are rejected "
      "(85 -> 36)", plans["core.customer"].rejected == 85 and only_errors["core.customer"].rejected < 85
      and dict(only_errors["core.customer"].ignored).get("null_email", "").startswith("severity warning"),
      str(only_errors["core.customer"].rejected))
broken = replace(checks_all[0], id="broken", table="core.nothing")
plan_b = plan_load(source, [broken], ["core.nothing"], Options())[0]
check("a table that cannot be read is reported in words, not as a crash", not plan_b.movable and plan_b.problem)
failing_target = make_warehouse(("clean", "reject"))          # no dq_load schema: the write test must fail
try:
    load_tables(source, failing_target, plans4, opts, None, "x")
    check("a warehouse that cannot be written to is refused before anything is written", False)
except RuntimeError as exc:
    check("a warehouse that cannot be written to is refused before anything is written",
          "cannot be prepared" in str(exc) and one(failing_target, "SELECT COUNT(*) FROM clean.sqlite_master") == 0, str(exc))

# ---- 8. hiding, binary columns, the SQL of other databases
hide_options = Options(hide_sensitive=True)
src8, wh8, _, _, plans8, res8 = fresh(hide=True, options=hide_options)
shared = rows(wh8, "SELECT national_id, COUNT(*) FROM reject.core_customer GROUP BY 1 HAVING COUNT(*) > 1")
check("with hide_sensitive the national id becomes a fingerprint (h:...), the same id gives the same fingerprint",
      shared and all(str(v).startswith("h:") for v, _ in shared)
      and one(wh8, "SELECT COUNT(*) FROM clean.core_customer WHERE national_id NOT LIKE 'h:%'") == 0)
check("emails are shaped with * and the key column customer_id is never hidden",
      one(wh8, "SELECT COUNT(*) FROM clean.core_customer WHERE email NOT LIKE '%*%@%'") == 0
      and one(wh8, "SELECT MIN(customer_id) FROM clean.core_customer") == 1)
hidden8 = {r.table: r.hidden_columns for r in res8}
check("the result names the hidden columns (national_id, email, phone)",
      hidden8["core.customer"] == ["email", "national_id", "phone"], str(hidden8["core.customer"]))
proof8 = verify_warehouse(*[wh8, fresh(hide=True, options=Options(hide_sensitive=True))[4],
                            fresh(hide=True, options=Options(hide_sensitive=True))[5], Options(hide_sensitive=True)])
check("checks on hidden columns are not run on the warehouse (they would judge fingerprints), the others pass",
      any(p["status"] == "skipped" for p in proof8) and all(p["failing rows"] == 0 for p in proof8))
with source.begin() as conn:
    conn.execute(text("CREATE TABLE core.blobs (id INTEGER PRIMARY KEY, note TEXT, data BLOB, made DATETIME)"))
    conn.execute(text("INSERT INTO core.blobs VALUES (1, 'a', X'0102FF', '2026-01-02 03:04:05'), (2, NULL, NULL, NULL)"))
_, wh9, _, _, _, res9 = fresh(source=source, tables=["core.blobs"], checks=[])
check("a binary column and a timestamp survive the move",
      res9[0].status == "loaded" and one(wh9, "SELECT hex(data) FROM clean.core_blobs WHERE id = 1") == "0102FF"
      and one(wh9, "SELECT made FROM clean.core_blobs WHERE id = 1").startswith("2026-01-02 03:04:05"), str(res9))
src_table = read_source(source, "core.customer")
clean_t, reject_t, _ = build_tables(src_table, "core.customer", ["customer_id"], Options(), set())
from sqlalchemy.dialects import mssql, postgresql                          # noqa: E402
ddl = {name: str(CreateTable(table).compile(dialect=d)) for name, table, d in
       (("mssql clean", clean_t, mssql.dialect()), ("postgresql clean", clean_t, postgresql.dialect()),
        ("mssql reject", reject_t, mssql.dialect()), ("postgresql reject", reject_t, postgresql.dialect()))}
check("the warehouse tables can be written in the SQL of SQL Server and PostgreSQL, with their primary key",
      all("CREATE TABLE" in v for v in ddl.values()) and "PRIMARY KEY" in ddl["mssql clean"]
      and "PRIMARY KEY" in ddl["postgresql clean"] and "reject_reason" in ddl["mssql reject"]
      and "PRIMARY KEY" not in ddl["postgresql reject"], ddl["mssql clean"][:200])
from sqlalchemy import Column, MetaData, Table                             # noqa: E402
collated = Table("t", MetaData(), Column("id", mssql.INTEGER, primary_key=True), schema="core",
                 *[Column(n, mssql.VARCHAR(20, collation="SQL_Latin1_General_CP1_CI_AS")) for n in ("a", "b")])
collated_ddl = str(CreateTable(build_tables(collated, "core.t", ["id"], Options(), set())[0]).compile(dialect=postgresql.dialect()))
check("the key column is a plain INTEGER NOT NULL (not SERIAL, not IDENTITY: explicit values must be accepted), "
      "a date stays a date, and the collation of a SQL Server column is not copied (PostgreSQL does not have it)",
      "customer_id INTEGER NOT NULL" in ddl["postgresql clean"] and "birth_date DATE" in ddl["postgresql clean"]
      and "IDENTITY" not in ddl["mssql clean"].upper() and "SERIAL" not in ddl["postgresql clean"]
      and "COLLATE" not in collated_ddl and collated.c.a.type.collation, collated_ddl)
check(f"a load reads the source in chunks of {CHUNK} rows and the modes are named", CHUNK == 2000 and set(MODES) == {"replace", "add"})

# ---- 9. the targets
saved = {n: os.environ.pop(n, None) for names in targets.ENV_NAMES.values() for n in names}
try:
    check("with no settings both targets say what is missing",
          [(k, len(m)) for k, _, m in targets.available_targets()] == [("local", 4), ("azure", 4)])
    try:
        targets.settings_for("azure")
        check("a missing Azure setting is explained", False)
    except targets.TargetError as exc:
        check("a missing Azure setting is explained in words and points to the .env file",
              "AZURE_SQL_HOST" in str(exc) and ".env" in str(exc), str(exc))
    os.environ.update(AZURE_SQL_HOST="myserver.database.windows.net", AZURE_SQL_DB="dwh", AZURE_SQL_USER="loader",
                      AZURE_SQL_PASSWORD="S3cret!pw@1")
    settings = targets.settings_for("azure")
    url = str(targets.make_url(settings).render_as_string(hide_password=False))
    check("the Azure URL asks for an encrypted connection, does not trust unknown certificates, uses ODBC Driver 18",
          "Encrypt=yes" in url and "TrustServerCertificate=no" in url and "ODBC+Driver+18" in url
          and "myserver.database.windows.net:1433" in url, url.replace("S3cret%21pw%401", "***"))
    check("the label of a target never holds the password",
          "S3cret" not in settings.label and "S3cret" not in repr(settings) and "S3cret" not in str(targets.make_url(settings)))
    try:
        targets.typed_target("Oracle", "h", 1, "d", "u", "p", check=False)
        check("an unknown target type is refused", False)
    except targets.TargetError as exc:
        check("an unknown target type is refused in words", "unknown type" in str(exc))
    try:
        targets.typed_target("PostgreSQL", "", 5432, "d", "u", "p", check=False)
        check("an empty host is refused", False)
    except targets.TargetError as exc:
        check("typed details that are incomplete are refused in words", "host" in str(exc), str(exc))
    typed = targets.typed_target("PostgreSQL", "db.abc.eu-west-1.rds.amazonaws.com", 5432, "d", "u", "pw", check=False)
    local = targets.typed_target("PostgreSQL", "localhost", 5432, "d", "u", "pw", check=False)
    check("a typed target on a cloud host counts as cloud, one on localhost does not", typed.cloud and not local.cloud)
    check("the Azure firewall message is explained in words",
          "firewall" in targets.explain(Exception("Client with IP address '1.2.3.4' is not allowed to access the server")))
finally:
    for name, value in saved.items():
        os.environ.pop(name, None)
        if value is not None:
            os.environ[name] = value

print(f"\n{sum(done)} of {len(done)} passed")
sys.exit(0 if all(done) else 1)
