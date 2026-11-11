"""Self-test for the SQL generator, on the small SQLite copy of BankDemo.
Needs no SQL Server.

Usage: python -m scripts.check_sqlgen
"""
from sqlalchemy import text
from sqlalchemy.dialects import mssql, oracle, postgresql

from src.checks.definition import load_checks, parse_checks
from src.checks.rows import fetch_bad_rows, primary_key
from src.checks.sample_db import make_minibank
from src.checks.sqlgen import build_queries, clean_select

engine = make_minibank()
pack = load_checks("src/checks/packs/bankdemo.yml")
results = []

# 1. every planted defect is counted exactly, by SQL that runs inside the database
with engine.connect() as conn:
    expected = dict(conn.execute(text("SELECT check_name, expected_count FROM lab.answer_key")).all())
    for check in pack:
        if check.id not in expected:
            continue
        queries = build_queries(check)
        found = conn.execute(queries.failed).scalar()
        results.append((f"{check.id}: found {found}, planted {expected[check.id]}",
                        found == expected[check.id]))

    # 2. other check types and edge cases
    extra = parse_checks({"checks": [
        {"id": "pair", "type": "unique", "table": "core.account", "columns": ["customer_id", "currency_code"]},
        {"id": "empty", "type": "row_count", "table": "core.customer", "params": {"min": 5000}},
        {"id": "fine", "type": "row_count", "table": "core.customer", "params": {"min": 1, "max": 3000}},
        {"id": "mine", "type": "custom_sql", "table": "core.account",
         "params": {"sql": "SELECT account_id FROM core.account WHERE balance < 0;"}},
    ]})
    value = {c.id: conn.execute(build_queries(c).failed).scalar() for c in extra}
    results += [
        ("row_count: too few rows fails the whole table", value["empty"] == 2000),
        ("row_count: within range passes", value["fine"] == 0),
        ("custom_sql: runs a SELECT and counts its rows", value["mine"] == 7),
        ("unique on two columns works", value["pair"] > 0),
    ]
    sample = conn.execute(build_queries(pack[0], sample_limit=5).sample).all()
    results.append(("the sample is limited to 5 rows", len(sample) == 5))

# 3. we can see WHICH rows are bad, not only how many
by_id = {c.id: c for c in pack}
cols, rows = fetch_bad_rows(engine, by_id["orphan_account_id"], limit=None)
results += [
    ("bad rows: the primary key comes first", cols == ["transaction_id", "account_id"]),
    ("bad rows: all 40 orphan transactions returned", len(rows) == 40),
    ("bad rows: they are exactly every 499th transaction",
     [r[0] for r in rows] == [499 * k for k in range(1, 41)]),
]
cols, rows = fetch_bad_rows(engine, by_id["future_birth_date"], limit=None)
results.append(("bad rows: future birth dates are customers 333, 666, ...",
                [r[0] for r in rows] == [333, 666, 999, 1332, 1665, 1998]))
cols, rows = fetch_bad_rows(engine, by_id["duplicate_national_id"], limit=None)
results.append(("bad rows: duplicates come back in pairs (40 rows, 20 extra)", len(rows) == 40))
results.append(("primary key of core.loan is found", primary_key(engine, "core.loan") == ["loan_id"]))

# 4. dangerous custom SQL is refused
for bad in ["DELETE FROM core.account", "SELECT 1; DROP TABLE x", "SELECT 1 WHERE exec x"]:
    try:
        clean_select(bad)
        results.append((f"refused: {bad}", False))
    except ValueError:
        results.append((f"refused: {bad}", True))

# 5. the same definition becomes the right SQL for each database
sample_query = build_queries(pack[0]).sample
for name, dialect, word in [("SQL Server", mssql.dialect(), "TOP"),
                            ("PostgreSQL", postgresql.dialect(), "LIMIT"),
                            ("Oracle", oracle.dialect(), "FETCH FIRST")]:
    sql = str(sample_query.compile(dialect=dialect))
    results.append((f"{name} sample query uses {word}", word in sql))

failed = 0
for label, ok in results:
    failed += not ok
    print(f"{'ok  ' if ok else 'FAIL'} {label}")
print(f"\n{len(results) - failed} of {len(results)} passed")
raise SystemExit(1 if failed else 0)
