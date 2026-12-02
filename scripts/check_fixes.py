"""Self-test of the fix suggestions. It needs no database server: it uses the SQLite copy of BankDemo.

Usage: python -m scripts.check_fixes

 1. which options each failing check gets, and that checks without row-level rules only get 'review'
 2. every option is APPLIED to a fresh copy of the data: it changes exactly the failing rows,
    and the same check then finds nothing left to fix
 3. the SQL is written for SQL Server, PostgreSQL, Oracle and SQLite, with the values written in
 4. the script: preview, transaction, row count and a final ROLLBACK, never an active COMMIT
 5. values the person chooses (a date, a number, one of the allowed values) and bad input
 6. safety: making suggestions only reads, a table with no key, a composite key, several checks in one script
"""
from __future__ import annotations

import re
import sys
from dataclasses import replace

from sqlalchemy import create_engine, event, text
from sqlalchemy.pool import StaticPool

from src.checks.definition import CheckDef, load_checks
from src.checks.runner import run_checks
from src.checks.sample_db import make_minibank
from src.fixes.suggest import (DIALECTS, WRAPPERS, combined_script, make_script, primary_keys_of,
                               suggest_fix, suggest_fixes)
from src.inspector.scan import scan

PACK = "src/checks/packs/bankdemo.yml"
done = []


def check(label, ok, detail=""):
    done.append(bool(ok))
    print(f"{'ok  ' if ok else 'FAIL'} {label}" + (f"\n       {detail}" if detail and not ok else ""))


def one(engine, sql):
    with engine.connect() as conn:
        return conn.execute(text(sql)).scalar_one()


checks = load_checks(PACK)
by_id = {c.id: c for c in checks}
source = make_minibank()
meta = scan(source, "mini", profile=False)
results = run_checks(source, checks, meta)
res = {r.check_id: r for r in results}
keys = primary_keys_of(source, checks)
failing = [r for r in results if r.status == "fail"]

# ---- 1. the options
sugs = {s.check_id: s for s in suggest_fixes(checks, results, "sqlite", keys, meta)}
check("every failing check gets a suggestion, the biggest first",
      set(sugs) == {r.check_id for r in failing} and list(sugs) == sorted(sugs, key=lambda i: (-res[i].failed_rows, i)),
      str(list(sugs)))
check("passing checks get none", not any(r.check_id in sugs for r in results if r.status != "fail"))
expect = {
    "null_channel": ["set_value", "delete", "review"],
    "duplicate_national_id": ["keep_first_clear", "keep_first_delete", "review"],
    "invalid_email_format": ["set_null", "delete", "review"],
    "unknown_status": ["set_value", "set_null", "delete", "review"],
    "negative_amount": ["clamp", "flip_sign", "set_null", "delete", "review"],
    "future_birth_date": ["clamp", "set_null", "delete", "review"],
    "end_before_start": ["swap", "delete", "review"],
    "orphan_account_id": ["set_null", "delete", "review"],
}
for cid, keys_wanted in expect.items():
    got = [o.key for o in sugs[cid].options]
    check(f"{cid}: {', '.join(keys_wanted)}", got == keys_wanted, str(got))
check("'review' is always the last option and has no statement",
      all(s.options[-1].key == "review" and not s.options[-1].statement for s in sugs.values()))
check("an option that changes rows knows how many (the failing rows)",
      all(o.changes == s.failed_rows for s in sugs.values() for o in s.options if o.statement))
check("a referential check also explains that the parent row is often missing",
      any("add the missing rows" in n for n in sugs["orphan_account_id"].notes))
check("a check that looks at one column also lists the different bad values",
      bool(sugs["unknown_status"].values_sql) and not sugs["duplicate_national_id"].values_sql)

table_level = [
    CheckDef(id="rc", type="row_count", table="core.customer", params={"min": 5000}, description="size"),
    CheckDef(id="ct", type="column_type", table="core.customer", columns=["birth_date"],
             params={"expected": "string"}, description="type"),
    CheckDef(id="cq", type="custom_sql", table="core.customer", params={"sql": "select * from core.customer"},
             description="mine"),
]
table_results = run_checks(source, table_level, meta)
for c, r in zip(table_level, table_results):
    r = replace(r, status="fail", failed_rows=max(r.failed_rows, 1))
    s = suggest_fix(c, r, "sqlite", ["customer_id"], meta)
    check(f"{c.type}: only 'review', with a note", [o.key for o in s.options] == ["review"] and s.notes, str(s.options))

# ---- 2. every option, applied for real
def apply(option, check_id, dialect="sqlite"):
    engine = make_minibank()
    with engine.begin() as conn:
        changed = conn.execute(text(option.statement)).rowcount
    return engine, changed


applied = 0
for cid, s in sugs.items():
    if s.check_id in ("null_birth_date",):
        continue
    for o in s.options:
        if not o.statement:
            continue
        engine, changed = apply(o, cid)
        after = run_checks(engine, [by_id[cid]], meta)[0]
        applied += 1
        ok = changed == s.failed_rows and after.failed_rows == 0
        check(f"{cid} / {o.key}: changed {changed} rows (expected {s.failed_rows}); the check then finds {after.failed_rows}",
              ok)
check(f"{applied} options were applied in all", applied >= 30, str(applied))

# every option touches only the failing rows of its own table
engine, _ = apply(sugs["duplicate_national_id"].option("keep_first_delete"), "duplicate_national_id")
check("keep_first_delete keeps one row of every group (customers left = 200 - 20 duplicates)",
      one(engine, "select count(*) from core.customer") == one(source, "select count(*) from core.customer") - 20)
engine, _ = apply(sugs["duplicate_national_id"].option("keep_first_clear"), "duplicate_national_id")
check("keep_first_clear deletes nothing and keeps the lowest key",
      one(engine, "select count(*) from core.customer") == one(source, "select count(*) from core.customer")
      and one(engine, "select count(*) from core.customer where national_id is null")
      == one(source, "select count(*) from core.customer where national_id is null") + 20)
engine, _ = apply(sugs["end_before_start"].option("swap"), "end_before_start")
check("swap puts each date in the other column (no value is lost)",
      one(engine, "select count(*) from core.loan where end_date < start_date") == 0
      and one(engine, "select count(*) from core.loan") == one(source, "select count(*) from core.loan"))
engine, _ = apply(sugs["negative_amount"].option("flip_sign"), "negative_amount")
check("flip_sign changes the sign and nothing else (sum of absolute values stays the same)",
      one(engine, "select sum(abs(amount)) from core.\"transaction\"")
      == one(source, "select sum(abs(amount)) from core.\"transaction\""))
engine, _ = apply(sugs["negative_amount"].option("clamp"), "negative_amount")
check("clamp moves the negative amounts to 0 and keeps every row",
      one(engine, "select count(*) from core.\"transaction\" where amount < 0") == 0
      and one(engine, "select count(*) from core.\"transaction\"")
      == one(source, "select count(*) from core.\"transaction\""))

# ---- 3. SQL for each database
placeholder = re.compile(r":[a-z_]+_\d+|%\(|\?")
for dialect in DIALECTS:
    ss = suggest_fixes(checks, results, dialect, keys, meta)
    texts = [x for s in ss for x in [s.preview_sql, s.values_sql, *[o.statement for o in s.options]] if x]
    check(f"{dialect}: {len(texts)} statements, none with an unfilled placeholder",
          texts and not any(placeholder.search(t) for t in texts),
          next((t for t in texts if placeholder.search(t)), ""))
ms = {s.check_id: s for s in suggest_fixes(checks, results, "mssql", keys, meta)}
check("SQL Server: the table 'transaction' is quoted and the preview uses TOP",
      "core.[transaction]" in ms["negative_amount"].option("clamp").statement
      and "SELECT TOP 20" in ms["negative_amount"].preview_sql)
os_ = {s.check_id: s for s in suggest_fixes(checks, results, "oracle", keys, meta)}
check("Oracle: the preview uses FETCH FIRST and the aliases are written without AS",
      "FETCH FIRST 20 ROWS ONLY" in os_["negative_amount"].preview_sql
      and " AS f" not in os_["negative_amount"].option("clamp").statement)
ps = {s.check_id: s for s in suggest_fixes(checks, results, "postgresql", keys, meta)}
check("PostgreSQL: the preview uses LIMIT", "LIMIT 20" in ps["negative_amount"].preview_sql)
check("values are written into the statement ('UNKNOWN', 0, the allowed value)",
      "'UNKNOWN'" in ms["null_channel"].option("set_value").statement
      and "THEN 0 ELSE" in ms["negative_amount"].option("clamp").statement
      and "'ACTIVE'" in ms["unknown_status"].option("set_value").statement)
try:
    suggest_fix(by_id["null_channel"], res["null_channel"], "mysql", ["transaction_id"], meta)
    check("an unknown database type is refused", False)
except ValueError as exc:
    check("an unknown database type is refused with a clear message", "mysql" in str(exc), str(exc))

# ---- 4. the script
for dialect in DIALECTS:
    s = {x.check_id: x for x in suggest_fixes(checks, results, dialect, keys, meta)}["negative_amount"]
    script = make_script(s, s.option("clamp"), dialect, "TEST")
    lines = [l.strip() for l in script.splitlines() if l.strip()]
    active = [l for l in lines if not l.startswith("--")]
    w = WRAPPERS[dialect]
    check(f"{dialect}: the script ends with {w['rollback']} and has no active COMMIT",
          active[-1] == w["rollback"] and not any(l.upper().startswith("COMMIT") for l in active), "\n".join(active[-3:]))
    check(f"{dialect}: the script starts a transaction before the change"
          if w["begin"] else f"{dialect}: there is no BEGIN (the session starts the transaction)",
          (w["begin"] in active and active.index(w["begin"]) < next(i for i, l in enumerate(active) if l.startswith("UPDATE")))
          if w["begin"] else not any(l.startswith("BEGIN") for l in active))
    check(f"{dialect}: the preview comes before the change and the row count is named in a comment",
          script.index("Preview") < script.index("\nUPDATE ") and "should touch 28 rows" in script)
check("SQL Server prints the row count (@@ROWCOUNT)", "@@ROWCOUNT" in make_script(
    ms["negative_amount"], ms["negative_amount"].option("clamp"), "mssql", "T"))
try:
    make_script(ms["negative_amount"], ms["negative_amount"].option("review"), "mssql")
    check("'review' cannot be made into a script", False)
except ValueError:
    check("'review' cannot be made into a script", True)

# ---- 5. chosen values
nb = by_id["null_birth_date"]
s = suggest_fix(nb, res["null_birth_date"], "sqlite", keys["core.customer"], meta)
o = s.option("set_value")
check("a date has no default: the option asks for a value and has no statement yet",
      o.needs_value and not o.statement, str(o))
s = suggest_fix(nb, res["null_birth_date"], "sqlite", keys["core.customer"], meta, {"set_value": "1900-01-01"})
o = s.option("set_value")
engine, changed = apply(o, "null_birth_date")
check("a date typed by the person is used (and fixes the check)",
      o.statement and "1900-01-01" in o.statement and changed == res["null_birth_date"].failed_rows
      and run_checks(engine, [nb], meta)[0].failed_rows == 0, o.statement)
s = suggest_fix(nb, res["null_birth_date"], "sqlite", keys["core.customer"], meta, {"set_value": "next week"})
check("a wrong date is explained, not turned into SQL",
      not s.option("set_value").statement and "not a date" in s.option("set_value").explanation,
      s.option("set_value").explanation)
us = by_id["unknown_status"]
s = suggest_fix(us, res["unknown_status"], "sqlite", keys["core.account"], meta, {"set_value": "CLOSED"})
check("the person picks one of the allowed values", "'CLOSED'" in s.option("set_value").statement
      and s.option("set_value").choices == ["ACTIVE", "DORMANT", "CLOSED"])
nc = by_id["null_channel"]
quote = "it's"
s = suggest_fix(nc, res["null_channel"], "sqlite", keys["core.transaction"], meta, {"set_value": quote})
engine, changed = apply(s.option("set_value"), "null_channel")
check("a quote inside a value is written safely (it's)",
      "'it''s'" in s.option("set_value").statement and one(engine, "select count(*) from core.\"transaction\" where channel = 'it''s'") == changed)
bad = by_id["negative_amount"]
nm = replace(by_id["null_email"], id="null_amount", table="core.transaction", columns=["amount"])
s = suggest_fix(nm, res["null_email"], "sqlite", keys["core.transaction"], meta, {"set_value": "lots"})
check("a word for a number column is explained", "not a" in s.option("set_value").explanation
      and not s.option("set_value").statement, s.option("set_value").explanation)

# ---- 6. safety and special cases
class Spy:
    def __init__(self, engine):
        self.statements = []
        event.listen(engine, "before_cursor_execute", self.seen)

    def seen(self, conn, cursor, statement, *rest):
        self.statements.append(statement.strip())


engine = make_minibank()
spy = Spy(engine)
fresh_keys = primary_keys_of(engine, checks)
fresh_results = run_checks(engine, checks, meta)
before = len(spy.statements)
fresh_keys = primary_keys_of(engine, checks)
suggest_fixes(checks, fresh_results, "mssql", fresh_keys, meta)
check("making suggestions runs nothing on the database (only the keys are read, from the catalog)",
      all(s.upper().startswith(("PRAGMA", "SELECT")) for s in spy.statements[before:]))
check("suggestions are made without a scan too (then only the options that need no column facts)",
      {o.key for o in suggest_fix(by_id["invalid_email_format"], res["invalid_email_format"], "sqlite",
                                  ["customer_id"], None).options} == {"delete", "review"})

solo = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
with solo.begin() as conn:
    conn.execute(text("ATTACH DATABASE ':memory:' AS core"))
with solo.begin() as conn:
    conn.execute(text("CREATE TABLE core.line (order_id INTEGER, line_no INTEGER, sku TEXT, "
                      "PRIMARY KEY (order_id, line_no))"))
    conn.execute(text("CREATE TABLE core.loose (a INTEGER, sku TEXT)"))
    conn.execute(text("INSERT INTO core.line VALUES (1,1,'a'),(1,2,NULL),(2,1,NULL),(2,2,'b')"))
    conn.execute(text("INSERT INTO core.loose VALUES (1,NULL)"))
c1 = CheckDef(id="line_sku", type="not_null", table="core.line", columns=["sku"], description="sku")
r1 = run_checks(solo, [c1])[0]
k1 = primary_keys_of(solo, [c1])["core.line"]
s = suggest_fix(c1, r1, "sqlite", k1, None)
check("a composite primary key is understood", k1 == ["order_id", "line_no"] and r1.failed_rows == 2, str(k1))
with solo.begin() as conn:
    changed = conn.execute(text(s.option("delete").statement)).rowcount
check("with a composite key, delete removes exactly the failing rows",
      changed == 2 and one(solo, "select count(*) from core.line") == 2)
c2 = CheckDef(id="loose_sku", type="not_null", table="core.loose", columns=["sku"], description="sku")
r2 = run_checks(solo, [c2])[0]
s = suggest_fix(c2, r2, "sqlite", [], None)
check("a table without a primary key only gets 'review', and says why",
      [o.key for o in s.options] == ["review"] and "primary key" in " ".join(s.notes))
c3 = CheckDef(id="line_pair", type="not_null", table="core.line", columns=["sku", "line_no"], description="two")
s = suggest_fix(c3, replace(r1, check_id="line_pair"), "sqlite", k1, None)
check("a not-null check on two columns has no single value to fill in",
      [o.key for o in s.options] == ["delete", "review"] and s.notes, str([o.key for o in s.options]))
dup2 = CheckDef(id="dup_two", type="unique", table="core.line", columns=["order_id", "sku"], description="x")
s = suggest_fix(dup2, replace(r1, check_id="dup_two"), "sqlite", k1, None)
check("keep-the-first needs a one-column key: with a composite key only 'review' is offered",
      [o.key for o in s.options] == ["review"] and s.notes)

# a column that refuses empty values never gets 'clear the value'
import copy                                                                      # noqa: E402
strict = copy.deepcopy(meta)
for t in strict.tables:
    for c in t.columns:
        if (t.full_name, c.name) in {("core.transaction", "amount"), ("core.transaction", "account_id"),
                                     ("core.account", "status"), ("core.account", "balance")}:
            c.nullable = False
strict_sugs = {s.check_id: s for s in suggest_fixes(checks, results, "mssql", keys, strict)}
check("a NOT NULL column is never offered 'clear the value' (negative_amount, orphan_account_id, unknown_status)",
      [o.key for o in strict_sugs["negative_amount"].options] == ["clamp", "flip_sign", "delete", "review"]
      and [o.key for o in strict_sugs["orphan_account_id"].options] == ["delete", "review"]
      and [o.key for o in strict_sugs["unknown_status"].options] == ["set_value", "delete", "review"])
check("a nullable column in the same scan still gets it (email)",
      "set_null" in [o.key for o in strict_sugs["invalid_email_format"].options])
check("the delete explanation names the tables that refer to this one and the foreign key rule",
      "core.account (customer_id)" in sugs["duplicate_national_id"].option("keep_first_delete").explanation
      and "foreign key" in sugs["duplicate_national_id"].option("keep_first_delete").explanation)

picked = [(sugs["negative_amount"], sugs["negative_amount"].option("clamp")),
          (sugs["unknown_status"], sugs["unknown_status"].option("set_value")),
          (sugs["end_before_start"], sugs["end_before_start"].option("review"))]
bundle = combined_script(picked, "mssql", "TEST")
active = [l.strip() for l in bundle.splitlines() if l.strip() and not l.strip().startswith("--")]
check("one script for several checks: one BEGIN, the statements in order, one ROLLBACK at the end, 'review' left out",
      active.count("BEGIN TRANSACTION;") == 1 and active[-1] == "ROLLBACK TRANSACTION;"
      and sum(l.startswith("UPDATE") for l in active) == 2 and not any(l.startswith("COMMIT") for l in active)
      and bundle.index("negative_amount") < bundle.index("unknown_status"))
engine = make_minibank()
sq = {s.check_id: s for s in suggest_fixes(checks, results, "sqlite", keys, meta)}
with engine.begin() as conn:
    for sg, opt in picked[:2]:
        conn.execute(text(sq[sg.check_id].option(opt.key).statement))
after = run_checks(engine, [by_id["negative_amount"], by_id["unknown_status"]], meta)
check("the two chosen fixes together fix both checks", all(r.failed_rows == 0 for r in after))
try:
    combined_script([(sugs["end_before_start"], sugs["end_before_start"].option("review"))], "mssql")
    check("a script with nothing to run is refused", False)
except ValueError:
    check("a script with nothing to run is refused", True)

print(f"\n{sum(done)} of {len(done)} passed")
sys.exit(0 if all(done) else 1)
