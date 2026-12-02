"""Self-test of staging and the move after it. It needs no database server: the source is the SQLite copy of BankDemo,
staging and the target are empty SQLite databases with the schemas attached (stg, clean, reject, dq_load).

Usage: python -m scripts.check_staging

 1. staging: an exact copy of the chosen tables, a log, the source only read, a bad table does not stop the others
 2. the checks run on the staging copy give the same answers as on the source
 3. the dry run of the move gives the same rejected rows as the Phase 9 loader reading the source
 4. scope "clean": the same clean rows as Phase 9, the rejects with the names of the source tables, proved by the checks
 5. scope "all": every row moves, exactly the bad rows are marked
 6. staging and the target in the same database, and the staging copy is left untouched
 7. transformations: every change on a table of messy values, and what is kept apart
 8. mistakes are explained in words and stop only their own table
 9. safety: the reject limit, tables without a key, a move that was changed afterwards is caught
"""
from __future__ import annotations

import os
import re
import sys
import tempfile
import warnings

from sqlalchemy import LargeBinary, create_engine, event, text

from src.checks.definition import CheckDef, load_checks
from src.checks.runner import run_checks
from src.checks.sample_db import make_minibank
from src.inspector.scan import scan
from src.staging.mover import (FLAG, SCOPES, MoveOptions, move_plan_rows, move_result_rows, move_tables, plan_move,
                               verify_move)
from src.staging.stage import (StageOptions, plan_stage, run_staging_checks, stage_name, stage_tables, staged_checks,
                               staged_tables)
from src.staging.transform import (TransformError, TableTransform, kind_of, load_transforms, parse_transforms,
                                   prepare)
from src.warehouse.loader import Options, load_tables, plan_load, read_source
from src.warehouse.sample_target import make_warehouse

warnings.filterwarnings("ignore")
PACK = "src/checks/packs/bankdemo.yml"
BANK = ["core.customer", "core.account", "core.transaction", "core.loan", "ref.currency"]
done = []


def check(label, ok, detail=""):
    done.append(bool(ok))
    print(f"{'ok  ' if ok else 'FAIL'} {label}" + (f"\n       {detail}" if detail and not ok else ""))


def one(engine, sql):
    with engine.connect() as conn:
        return conn.execute(text(sql)).scalar_one()


def rows(engine, sql):
    with engine.connect() as conn:
        return conn.execute(text(sql)).all()


KEYS = {"core.customer": "customer_id", "core.account": "account_id", "core.transaction": "transaction_id",
        "core.loan": "loan_id", "ref.currency": "currency_code"}


def make_source():
    """The SQLite copy of BankDemo; every statement that would change it is written down."""
    source = make_minibank()
    writes = []

    @event.listens_for(source, "before_cursor_execute")
    def spy(conn, cursor, statement, params, context, executemany):
        if re.match(r"\s*(INSERT|UPDATE|DELETE|CREATE|DROP|ALTER|REPLACE)", statement, re.I):
            writes.append(statement[:60])

    return source, writes


FILES = tempfile.TemporaryDirectory()


def make_shared(*schemas):
    """One SQLite database in files, with the schemas attached: staging and the target in the same database. Files,
    not memory, so that the read of staging and the write of the target use two connections, as on a real server."""
    engine = create_engine(f"sqlite:///{FILES.name}/main{len(os.listdir(FILES.name))}.db")

    @event.listens_for(engine, "connect")
    def attach(dbapi_connection, _):
        for schema in schemas:
            dbapi_connection.execute(f"ATTACH DATABASE '{FILES.name}/{id(engine)}_{schema}.db' AS {schema}")

    return engine


def pipeline(scope="clean", transforms=None, same=False, tables=None, checks=None, options=None, source=None):
    """stage, check, plan and move. Returns everything a test may want to look at."""
    source = source or make_source()[0]
    checks = load_checks(PACK) if checks is None else checks
    staging = make_shared("stg", "clean", "reject", "dq_load") if same else make_warehouse(("stg",))
    target = staging if same else make_warehouse()
    so = StageOptions()
    plans = plan_stage(source, tables or BANK, so)
    staged_results = stage_tables(source, staging, plans, so, "minibank")
    staged = staged_tables(staging, so)
    options = options or MoveOptions(scope=scope)
    move = plan_move(staging, checks, staged, options)
    results, made = move_tables(staging, target, move, options, transforms, "minibank")
    return dict(source=source, staging=staging, target=target, checks=checks, so=so, plans=plans, staged=staged,
                staged_results=staged_results, move=move, results=results, made=made, options=options)


def key_sum(engine, schema_table, key):
    return tuple(rows(engine, f"SELECT COUNT(*), SUM({key}) FROM {schema_table}")[0])


# ---- 1. staging ---------------------------------------------------------------------------
source, writes = make_source()
staging, so = make_warehouse(("stg",)), StageOptions()
plans = plan_stage(source, BANK + ["core.nothing"], so)
check("the dry run lists rows, columns and key of every table, and says why a table cannot be staged",
      {p.table: p.rows for p in plans if p.stageable} == {"core.customer": 2000, "core.account": 3000,
                                                          "core.transaction": 20000, "core.loan": 800, "ref.currency": 4}
      and [p.problem for p in plans if p.table == "core.nothing"][0].startswith("the table cannot be read")
      and all(p.key_columns for p in plans if p.stageable) and stage_name("core.account", so) == "stg.core_account")
results = stage_tables(source, staging, plans, so, "minibank")
check("the stageable tables are copied and verified, the other one is skipped with its reason, nothing stops",
      [r.status for r in results].count("staged") == 5 and all(r.verified for r in results if r.status == "staged")
      and [r.status for r in results if r.table == "core.nothing"] == ["skipped"])
same = True
for t in BANK:
    name = "stg." + t.replace(".", "_")
    quoted = t.replace("transaction", '"transaction"')
    same &= key_sum(staging, name, KEYS[t]) == key_sum(source, quoted, KEYS[t])
check("every staged table has the rows of its source table (count and sum of keys)", same)
cols = {r[1]: r for r in rows(staging, "PRAGMA stg.table_info('core_customer')")}
check("the staging table has the same columns, the same key and the same names",
      list(cols) == ["customer_id", "national_id", "full_name", "email", "phone", "birth_date", "branch_id"]
      and cols["customer_id"][5] == 1)
check("bad rows are copied too: nothing is rejected or changed in staging",
      one(staging, "SELECT COUNT(*) FROM stg.core_customer WHERE email IS NULL") == 40
      and one(staging, "SELECT COUNT(*) FROM stg.core_transaction WHERE amount < 0") == 28)
check("the source was only read: not one statement that writes ran on it", not writes, str(writes[:3]))
log = rows(staging, "SELECT source_table, staging_table, status, source_rows, staged_rows FROM stg.stage_log")
check("the staging log has one line per table", len(log) == 6 and ("core.account", "stg.core_account", "staged", 3000, 3000) in log)
staged = staged_tables(staging, so)
check("staged_tables lists the tables that are staged now (not the failed one)",
      staged == {t: "stg." + t.replace(".", "_") for t in BANK})
again = stage_tables(source, staging, plan_stage(source, ["core.account"], so), so, "minibank")
check("staging a table again replaces the copy (3000 rows, not 6000) and the log grows",
      again[0].verified and one(staging, "SELECT COUNT(*) FROM stg.core_account") == 3000
      and one(staging, "SELECT COUNT(*) FROM stg.stage_log WHERE source_table = 'core.account'") == 2
      and len(staged_tables(staging, so)) == 5)
bad = StageOptions(stage_schema="no spaces")
try:
    plan_stage(source, BANK, bad)
    named = False
except ValueError as exc:
    named = "letters, digits" in str(exc)
check("a schema name with a space is refused in words", named)

# ---- 2. the checks on staging --------------------------------------------------------------
checks = load_checks(PACK)
on_source = {r.check_id: (r.status, r.failed_rows) for r in run_checks(source, checks, scan(source, "minibank"))}
ran, left_out, rewritten = run_staging_checks(staging, checks, staged)
on_staging = {r.check_id: (r.status, r.failed_rows) for r in ran}
check("the checks on the staging copy answer exactly as on the source (every check, status and failing rows)",
      on_staging == on_source and len(on_staging) == len(checks) and not left_out, str(
          {k: (on_source[k], on_staging.get(k)) for k in on_source if on_source[k] != on_staging.get(k)}))
check("the checks were pointed at the staging tables (the table names and the parent of a reference)",
      all(c.table.startswith("stg.") for c in rewritten)
      and [c.params["ref_table"] for c in rewritten if c.type == "referential"].count("stg.core_account") == 1)
part = {"core.transaction": "stg.core_transaction"}
cut, why = staged_checks(checks, part)
reasons = dict(why)
check("a check is left out, with the reason, when its table or its parent is not staged",
      "the parent table core.account is not staged" in reasons["orphan_account_id"]
      and "core.customer is not staged" in reasons["null_email"] and "orphan_account_id" not in {c.id for c in cut})
custom = CheckDef(id="mine", type="custom_sql", params={"sql": "select 1"})
check("a custom SQL check cannot be pointed at staging and says so",
      dict(staged_checks([custom], staged)[1])["mine"].startswith("custom SQL"))
check("the whole run is over without a word about the source: still no write", not writes)

# ---- 3. the dry run equals Phase 9 ----------------------------------------------------------
options = MoveOptions()
move = plan_move(staging, checks, staged, options)
phase9 = plan_load(source, checks, BANK, Options())
mine = {move.original[p.table]: p for p in move.plans}
check("the dry run on staging rejects exactly the rows the Phase 9 loader rejects on the source (same keys)",
      all(mine[p.table].rejected_keys.keys() == p.rejected_keys.keys() and mine[p.table].total == p.total
          for p in phase9), str({p.table: (p.rejected, mine[p.table].rejected) for p in phase9}))
check("the counts are the answer key: 85 customers, 24 accounts, 467 transactions, 46 loans",
      {t: p.rejected for t, p in mine.items()} == {"core.customer": 85, "core.account": 24, "core.transaction": 467,
                                                   "core.loan": 46, "ref.currency": 0})
shown = move_plan_rows(move)
check("the preview rows use the names of the source tables", {r["table"] for r in shown} == set(BANK))
check("the cascade works on staging (an account rejected for its currency takes its transactions with it)",
      any(any(r.startswith("parent rejected: stg.core_account") for r in reasons_)
          for reasons_ in mine["core.transaction"].rejected_keys.values()))

# ---- 4. scope clean -------------------------------------------------------------------------
run = pipeline("clean", source=make_source()[0])
target, move, results, made, options = run["target"], run["move"], run["results"], run["made"], run["options"]
check("every table moves and every count adds up (read = written + rejected)",
      all(r.status == "loaded" and r.verified and r.source_rows == r.loaded_rows + r.rejected_rows for r in results)
      and [r.table for r in results].count("core.customer") == 1, str(move_result_rows(results)))
reference = make_warehouse()
ref_plans = plan_load(run["source"], run["checks"], BANK, Options())
load_tables(run["source"], reference, ref_plans, Options(), None, "reference")
same_rows = all(key_sum(target, "clean." + t.replace(".", "_"), KEYS[t]) == key_sum(reference, "clean." + t.replace(".", "_"), KEYS[t])
                for t in BANK)
check("the clean tables hold exactly the rows the Phase 9 loader writes (count and sum of keys, every table)", same_rows)
check("customers: 1915 clean rows and 85 in reject.core_customer; transactions: 19533 and 467",
      key_sum(target, "clean.core_customer", "customer_id")[0] == 1915
      and one(target, "SELECT COUNT(*) FROM reject.core_customer") == 85
      and key_sum(target, "clean.core_transaction", "transaction_id")[0] == 19533
      and one(target, "SELECT COUNT(*) FROM reject.core_transaction") == 467)
reasons_ = {r[0] for r in rows(target, "SELECT reject_reason FROM reject.core_transaction")}
check("the reject reasons name the checks and the SOURCE tables, never the staging ones",
      any("parent rejected: core.account" in r for r in reasons_) and not any("stg." in r for r in reasons_)
      and any("negative_amount" in r for r in reasons_))
check("no row is both clean and rejected", one(target, "SELECT COUNT(*) FROM clean.core_account c JOIN reject.core_account r "
                                               "ON r.account_id = c.account_id") == 0)
proof = verify_move(target, move, results, options, made)
check("the proof: the row-level checks run on the target find 0 failing rows (15 of them, none left out)",
      len(proof) == 15 and all(p["status"] == "pass" and p["failing rows"] == 0 for p in proof), str(proof))
check("the log says the scope", one(target, "SELECT COUNT(*) FROM dq_load.load_log WHERE source LIKE '%scope: clean%'") == 5)
nr = pipeline("clean", options=MoveOptions(scope="clean", copy_rejects=False))
check("without reject tables nothing is written to them", not rows(nr["target"], "SELECT name FROM reject.sqlite_master"))

# ---- 5. scope all ---------------------------------------------------------------------------
run = pipeline("all")
target, move, results, made, options = run["target"], run["move"], run["results"], run["made"], run["options"]
check("scope all: every row of every table moves (2000 customers, 3000 accounts, 20000 transactions, 800 loans)",
      all(r.status == "loaded" and r.verified for r in results)
      and [key_sum(target, "clean." + t.replace(".", "_"), KEYS[t])[0] for t in BANK] == [2000, 3000, 20000, 800, 4]
      and not rows(target, "SELECT name FROM reject.sqlite_master"))
check("the column dq_reject_reason marks exactly the bad rows (85 customers, 467 transactions) and is empty for the clean ones",
      one(target, f"SELECT COUNT(*) FROM clean.core_customer WHERE {FLAG} IS NOT NULL") == 85
      and one(target, f"SELECT COUNT(*) FROM clean.core_transaction WHERE {FLAG} IS NOT NULL") == 467
      and one(target, f"SELECT COUNT(*) FROM clean.core_customer WHERE {FLAG} IS NULL") == 1915)
sample = rows(target, f"SELECT {FLAG} FROM clean.core_customer WHERE customer_id = 50")[0][0]
check("a marked row names its checks (customer 50 has no email)", sample is not None and "null_email" in sample, str(sample))
clean_ids = {r[0] for r in rows(target, f"SELECT customer_id FROM clean.core_customer WHERE {FLAG} IS NULL")}
phase9_ids = {r[0] for r in rows(reference, "SELECT customer_id FROM clean.core_customer")}
check("the unmarked rows are exactly the clean rows of Phase 9", clean_ids == phase9_ids)
proof = verify_move(target, move, results, options, made)
check("the proof for scope all: every row moved and the marked rows are the expected ones",
      len(proof) == 5 and all(p["status"] == "pass" for p in proof), str(proof))
check("the scopes are named in words", set(SCOPES) == {"clean", "all"} and MoveOptions(scope="some").problems())

# ---- 6. one database for staging and target -------------------------------------------------
run = pipeline("clean", same=True)
engine = run["staging"]
check("staging and the target can be the same database (schemas stg, clean, reject, dq_load side by side)",
      all(r.status == "loaded" and r.verified for r in run["results"])
      and one(engine, "SELECT COUNT(*) FROM stg.core_customer") == 2000
      and one(engine, "SELECT COUNT(*) FROM clean.core_customer") == 1915)
check("the staging copy is not touched by the move (the bad rows are still there)",
      one(engine, "SELECT COUNT(*) FROM stg.core_customer WHERE email IS NULL") == 40)
out2, made2 = move_tables(engine, engine, run["move"], MoveOptions(scope="all"), None, "minibank")
check("moving again from the same staging copy with another scope works (the target is rebuilt)",
      all(r.verified for r in out2) and one(engine, "SELECT COUNT(*) FROM clean.core_customer") == 2000)

# ---- 7. transformations ---------------------------------------------------------------------
messy_source, _ = make_source()
with messy_source.begin() as conn:
    conn.execute(text("CREATE TABLE lab.messy (id INTEGER PRIMARY KEY, name TEXT, email TEXT, phone TEXT, "
                      "amount DECIMAL(18,2), status TEXT, qty INTEGER, born DATE, code TEXT)"))
    conn.execute(text("INSERT INTO lab.messy VALUES "
                      "(1, '  alice SMITH ', '  Alice@EXAMPLE.com ', '010-123 456', 12.35, 'a', -3, '2020-01-02', 'x-y'),"
                      "(2, NULL, '   ', NULL, NULL, 'z', NULL, NULL, NULL),"
                      "(3, 'BOB', 'bob@x.com', '', -7.25, 'b', 5, '2021-05-06', '')"))
spec = parse_transforms({"tables": {"lab.messy": {
    "columns": {"name": ["trim", "title"], "email": ["trim", "lower", "empty_to_null"], "phone": ["digits_only"],
                "amount": [{"round": 1}, {"default": 0}], "status": [{"map": {"a": "ACTIVE", "b": "BLOCKED"}}],
                "qty": ["abs"], "born": [{"default": "1900-01-01"}], "code": [{"replace": ["-", "_"]}]},
    "rename": {"name": "full_name"},
    "add": {"source_system": "TEST", "version": 2, "ratio": 0.5, "active": True, "since": "2026-01-01", "loaded_at": "$now"}}}})
mess = pipeline("all", transforms=spec, tables=["lab.messy"], checks=[], source=messy_source)
t = mess["target"]
got = {r[0]: r[1:] for r in rows(t, "SELECT id, full_name, email, phone, amount, status, qty, born, code FROM clean.lab_messy")}
check("text changes: trim and title, trim and lower and empty to null, digits only, replace",
      got[1][0] == "Alice Smith" and got[1][1] == "alice@example.com" and got[2][1] is None and got[1][2] == "010123456"
      and got[3][2] == "" and got[1][7] == "x_y", str(got))
check("number changes: round to 1 decimal (half up, away from zero), default for an empty value, abs, and map on text",
      abs(float(got[1][3]) - 12.4) < 1e-9 and float(got[2][3]) == 0 and abs(float(got[3][3]) + 7.3) < 1e-9
      and got[1][5] == 3 and got[3][5] == 5 and got[2][5] is None and got[1][4] == "ACTIVE" and got[2][4] == "z",
      str(got))
check("a date default fills the empty date and leaves the others", str(got[2][6]) == "1900-01-01" and str(got[1][6]) == "2020-01-02")
check("a column can be renamed, and an empty name stays empty", got[2][0] is None and
      [r[1] for r in rows(t, "PRAGMA clean.table_info('lab_messy')")][:2] == ["id", "full_name"])
extra = rows(t, "SELECT source_system, version, ratio, active, since, loaded_at FROM clean.lab_messy WHERE id = 1")[0]
check("added columns hold their fixed value, and $now is the time of the move",
      extra[0] == "TEST" and extra[1] == 2 and abs(float(extra[2]) - 0.5) < 1e-9 and extra[3] in (1, True)
      and str(extra[4]).startswith("2026-01-01") and extra[5] is not None and str(extra[5])[:4] >= "2026")
check("the transformations are listed in words for the page", any("name: trim, title" in l for l in mess["made"]["lab.messy"].lines)
      and any("rename name to full_name" in l for l in mess["made"]["lab.messy"].lines))

drop = parse_transforms({"tables": {"core.customer": {"drop": ["national_id", "phone"], "rename": {"customer_id": "id"}}}})
run = pipeline("clean", transforms=drop)
t = run["target"]
names = [r[1] for r in rows(t, "PRAGMA clean.table_info('core_customer')")]
check("dropped columns do not move, a key can be renamed and stays the key",
      names == ["id", "full_name", "email", "birth_date", "branch_id"]
      and [r[1] for r in rows(t, "PRAGMA clean.table_info('core_customer')") if r[5]] == ["id"]
      and one(t, "SELECT COUNT(*) FROM clean.core_customer") == 1915)
proof = verify_move(t, run["move"], run["results"], run["options"], run["made"])
skipped = {p["check"] for p in proof if p["status"] == "skipped"}
check("a check on a dropped column is left out of the proof (with the reason), the others still pass with 0",
      skipped == {"duplicate_national_id"} and all(p["failing rows"] == 0 for p in proof)
      and len([p for p in proof if p["status"] == "pass"]) == 14, str(proof))
rename = parse_transforms({"tables": {"core.account": {"rename": {"status": "state", "account_id": "id"}}}})
run = pipeline("clean", transforms=rename)
proof = verify_move(run["target"], run["move"], run["results"], run["options"], run["made"])
check("a check on a renamed column is still run, on the new name (unknown_status finds 0 in column state)",
      any(p["check"] == "unknown_status" and p["status"] == "pass" and p["failing rows"] == 0 for p in proof)
      and not any(p["status"] == "error" for p in proof), str(proof))
changed = parse_transforms({"tables": {"core.account": {"columns": {"status": ["upper"]}}}})
run = pipeline("clean", transforms=changed)
proof = verify_move(run["target"], run["move"], run["results"], run["options"], run["made"])
check("a check on a column that a transformation changed is left out of the proof (its values are no longer the judged ones)",
      any(p["check"] == "unknown_status" and p["status"] == "skipped" for p in proof))
bundled = load_transforms("src/staging/packs/bankdemo_transforms.yml")
run = pipeline("clean", transforms=bundled)
check("the transformation file that comes with the course works on BankDemo (customers, accounts, transactions)",
      all(r.status == "loaded" and r.verified for r in run["results"])
      and one(run["target"], "SELECT COUNT(*) FROM clean.core_customer WHERE source_system = 'BANKDEMO'") == 1915
      and one(run["target"], "SELECT COUNT(*) FROM clean.core_customer WHERE moved_at IS NOT NULL") == 1915
      and one(run["target"], "SELECT COUNT(*) FROM clean.core_account WHERE status IN ('ACTIVE', 'DORMANT', 'CLOSED')") == 2976,
      str(move_result_rows(run["results"])))

# ---- 8. mistakes are explained --------------------------------------------------------------
def fails(data):
    try:
        parse_transforms(data)
    except TransformError as exc:
        return str(exc)
    return ""


check("a file that is not a list of tables is explained", "must start with 'tables:'" in fails({"x": 1}))
check("an unknown change names the choices", "'shout' is not a known change" in fails(
    {"tables": {"a.b": {"columns": {"c": ["shout"]}}}}))
check("a change that needs a value says so, and one that takes none says so",
      "needs a value" in fails({"tables": {"a.b": {"columns": {"c": ["default"]}}}})
      and "takes no value" in fails({"tables": {"a.b": {"columns": {"c": [{"trim": 1}]}}}}))
check("bad arguments are explained (replace, round, map, rename, add, a table without a schema)",
      "two texts" in fails({"tables": {"a.b": {"columns": {"c": [{"replace": ["x"]}]}}}})
      and "0 to 10" in fails({"tables": {"a.b": {"columns": {"c": [{"round": 99}]}}}})
      and "at least one pair" in fails({"tables": {"a.b": {"columns": {"c": [{"map": {}}]}}}})
      and "letters, digits and _" in fails({"tables": {"a.b": {"rename": {"c": "no good"}}}})
      and "add must be" in fails({"tables": {"a.b": {"add": {"x": [1]}}}})
      and "schema.table" in fails({"tables": {"customer": {}}}))
check("several mistakes are all listed at once", fails({"tables": {"a.b": {"columns": {"c": ["shout", "default"]}}}}).count(";") == 1)
try:
    load_transforms("src/staging/packs/nothing.yml")
    problem = ""
except TransformError as exc:
    problem = str(exc)
check("a missing file is explained", "cannot be read" in problem)

source2, _ = make_source()
with source2.begin() as conn:
    conn.execute(text("CREATE TABLE lab.messy (id INTEGER PRIMARY KEY, name TEXT, amount DECIMAL(18,2), born DATE, qty INTEGER)"))
    conn.execute(text("INSERT INTO lab.messy VALUES (1, 'a', 1.5, '2020-01-01', 1)"))
st = make_warehouse(("stg",))
sp = plan_stage(source2, ["lab.messy"], StageOptions())
stage_tables(source2, st, sp, StageOptions(), "x")
cols = [(c.name, c.type) for c in read_source(st, "stg.lab_messy").columns]


def problems(**spec):
    return prepare(TableTransform("lab.messy", **spec), [(n, t) for n, t in cols], ["id"]).problems


p = problems(columns={"nothing": [("trim", None)]})
check("a column that does not exist is named", any("lab.messy.nothing" in x and "does not exist" in x for x in p), str(p))
p = problems(columns={"qty": [("upper", None)]})
check("a text change on a number is explained", any("upper works on text columns, but this column holds int" in x for x in p), str(p))
p = problems(columns={"id": [("abs", None)]})
check("a key cannot be changed", any("a key column cannot be changed" in x for x in p), str(p))
p = problems(drop=["id"])
check("a key cannot be dropped", any("a key column cannot be dropped" in x for x in p), str(p))
p = problems(columns={"born": [("default", "tomorrow-ish")]})
check("a default that does not fit the column is explained", any("default:" in x and "tomorrow-ish" in x for x in p), str(p))
p = problems(columns={"amount": [("map", {"1": "2"})]}) + problems(columns={"name": [("round", 2)]}) \
    + problems(columns={"born": [("abs", None)]})
check("map, round and abs on the wrong kind of column are explained",
      sum("works on" in x for x in p) == 3, str(p))
p = problems(rename={"name": "qty"})
check("two columns with the same new name are caught", any("used twice" in x for x in p), str(p))
p = problems(add={"NAME": "x"})
check("an added column with the name of an existing one is caught (any capitals)", any("already exists" in x for x in p), str(p))
p = problems(columns={"name": [("trim", None)]}, drop=["name"])
check("a column that is dropped cannot also be changed", any("dropped, so it cannot also be changed" in x for x in p), str(p))
check("a good transformation has no problem, and a binary column is of no kind a change works on",
      not problems(columns={"name": [("trim", None)]}, rename={"name": "title"}, add={"k": 1})
      and kind_of(LargeBinary()) == "other")

broken = parse_transforms({"tables": {"core.customer": {"columns": {"phone": ["abs"]}},
                                      "core.nothing": {"drop": ["x"]}}})
run = pipeline("clean", transforms=broken)
by = {r.table: r for r in run["results"]}
check("a bad transformation stops only its own table: customers fail with the reason, the others move",
      by["core.customer"].status == "failed" and "the transformation is not valid" in by["core.customer"].message
      and "abs works on number columns" in by["core.customer"].message
      and all(by[t].status == "loaded" for t in BANK if t != "core.customer"))
check("a failed transformation leaves nothing half written (no customer table in the target)",
      not rows(run["target"], "SELECT name FROM clean.sqlite_master WHERE name = 'core_customer'"))
check("a transformation for a table that is not staged is reported, not ignored",
      by["core.nothing"].status == "skipped" and "not staged" in by["core.nothing"].message)

# ---- 9. safety ------------------------------------------------------------------------------
run = pipeline("clean", options=MoveOptions(scope="clean", max_reject_pct=3.0))
by = {r.table: r for r in run["results"]}
check("a table with more rejected rows than the limit is not moved (customers 4.25% and loans 5.75% with a limit of 3%)",
      by["core.customer"].status == "skipped" and "the limit of 3.0%" in by["core.customer"].message
      and by["core.loan"].status == "skipped" and by["core.account"].status == "loaded")
no_key = pipeline("all", tables=["lab.answer_key"], checks=[])
check("a table without a primary key can be staged and moved when no check has to tell its rows apart",
      all(r.status == "staged" for r in no_key["staged_results"]) and all(r.status == "loaded" and r.verified for r in no_key["results"]))
no_key = pipeline("clean", tables=["lab.answer_key"], checks=[CheckDef(id="k", type="not_null", table="lab.answer_key",
                                                                         columns=["check_name"], severity="error")])
check("with a check that rejects rows a table without a key is not moved, and says why",
      no_key["results"][0].status == "skipped" and "no primary key" in no_key["results"][0].message)

run = pipeline("clean")
t = run["target"]
with t.begin() as conn:
    conn.execute(text("INSERT INTO clean.core_transaction (transaction_id, account_id, txn_type, amount, txn_date, channel) "
                      "VALUES (999999, 1, 'DEPOSIT', -5, '2026-01-01', 'ATM')"))
proof = verify_move(t, run["move"], run["results"], run["options"], run["made"])
check("a row added to the target afterwards that breaks a check is caught by the proof",
      any(p["check"] == "negative_amount" and p["failing rows"] == 1 and p["status"] == "fail" for p in proof))
run = pipeline("all")
with run["target"].begin() as conn:
    conn.execute(text("DELETE FROM clean.core_loan WHERE loan_id = 1"))
proof = verify_move(run["target"], run["move"], run["results"], run["options"], run["made"])
check("a row deleted from the target afterwards is caught by the proof of scope all",
      any(p["table"] == "core.loan" and p["status"] == "fail" for p in proof))
check("the options refuse equal schema names and a wrong reject limit",
      MoveOptions(clean_schema="a", reject_schema="a").problems() and MoveOptions(max_reject_pct=120).problems())

# ---- 10. the command-line tool ---------------------------------------------------------------
import contextlib  # noqa: E402
import io  # noqa: E402
from types import SimpleNamespace  # noqa: E402

import scripts.check_databases as databases  # noqa: E402
import scripts.stage_data as cli  # noqa: E402


def cli_run(source, staging, *argv):
    """Run the command-line tool against the SQLite databases. Returns (exit code, what it printed)."""
    databases.engines_from_environment = lambda wanted=None: ({"mssql": source}, {}, [])
    here = SimpleNamespace(engine=staging, label="test staging", cloud=False, key="local", dialect="sqlite")
    cli.open_target = lambda name, check=True: here
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = cli.main(list(argv))
    return code, out.getvalue()


cli_source = make_source()[0]
cli_db = make_shared("stg", "curated", "curated_reject", "dq_load")
code, said = cli_run(cli_source, cli_db, "move")
check("move before stage says what to do first", code == 2 and "Nothing is staged yet" in said)
code, said = cli_run(cli_source, cli_db, "stage", "--dry-run")
check("stage --dry-run lists the tables and writes nothing",
      code == 0 and "dry run: nothing was written" in said and "stg.core_customer" in said
      and not rows(cli_db, "SELECT name FROM stg.sqlite_master"))
code, said = cli_run(cli_source, cli_db, "stage")
check("stage copies the tables and says STAGING OK", code == 0 and "STAGING OK" in said and "2000" in said, said[-300:])
code, said = cli_run(cli_source, cli_db, "check")
check("check shows the failing checks on the copy (15 fail) and says it is done",
      code == 0 and "15 fail" in said and "STAGING CHECKS DONE" in said and "null_channel" in said, said[-300:])
code, said = cli_run(cli_source, cli_db, "move", "--dry-run")
check("move --dry-run shows the clean and rejected rows and writes nothing",
      code == 0 and "1915" in said and "dry run" in said and not rows(cli_db, "SELECT name FROM curated.sqlite_master"))
code, said = cli_run(cli_source, cli_db, "move")
check("move writes the clean rows to the curated schema and says MOVE OK",
      code == 0 and "MOVE OK" in said and one(cli_db, "SELECT COUNT(*) FROM curated.core_customer") == 1915
      and one(cli_db, "SELECT COUNT(*) FROM curated_reject.core_customer") == 85, said[-400:])
code, said = cli_run(cli_source, cli_db, "move", "--scope", "all", "--transforms", "src/staging/packs/bankdemo_transforms.yml")
check("move --scope all with the transformation file moves every row, lists the changes and says MOVE OK",
      code == 0 and "MOVE OK" in said and "changes on core.customer" in said
      and one(cli_db, "SELECT COUNT(*) FROM curated.core_customer") == 2000
      and one(cli_db, "SELECT COUNT(*) FROM curated.core_customer WHERE source_system = 'BANKDEMO'") == 2000, said[-400:])
code, said = cli_run(cli_source, cli_db, "move", "--transforms", "src/staging/packs/none.yml")
check("a transformation file that cannot be read is explained and nothing moves", code == 2 and "cannot be used" in said)
code, said = cli_run(cli_source, make_shared("stg", "curated", "curated_reject", "dq_load"), "all", "--tables", "core.account")
check("all runs the three steps for the chosen tables only",
      code == 0 and "STAGING OK" in said and "STAGING CHECKS DONE" in said and "MOVE OK" in said and "stg.core_loan" not in said and "stg.core_account" in said, said[-400:])
code, said = cli_run(cli_source, make_shared("stg", "curated", "curated_reject", "dq_load"), "all", "--dry-run")
check("all --dry-run stops after the preview of the copy", code == 0 and "dry run" in said and "STAGING CHECKS" not in said)

failed = [i for i, ok in enumerate(done) if not ok]
print(f"\n{sum(done)} of {len(done)} passed")
sys.exit(1 if failed else 0)
