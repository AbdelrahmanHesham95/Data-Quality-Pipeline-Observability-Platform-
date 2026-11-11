"""Self-test for the check runner, on the small SQLite copy of BankDemo.
Needs no SQL Server.

Usage: python -m scripts.check_runner
"""
import dataclasses
import json

from sqlalchemy import text

from src.checks.definition import load_checks, parse_checks
from src.checks.runner import run_check, run_checks, summarize
from src.checks.sample_db import make_minibank
from src.inspector.model import Column, DatabaseMeta, Table

engine = make_minibank()
pack = load_checks("src/checks/packs/bankdemo.yml")
with engine.connect() as c:
    expected = dict(c.execute(text("SELECT check_name, expected_count FROM lab.answer_key")).all())

meta = DatabaseMeta("mini", "sqlite", tables=[Table("core", "account", columns=[
    Column("balance", "decimal(18,2)", "decimal"), Column("status", "text", "string")])])

results = run_checks(engine, pack, meta)
by_id = {r.check_id: r for r in results}
ok_list = []


def check(label, ok):
    ok_list.append((label, bool(ok)))


# 1. every planted defect found exactly, with a status
for cid, n in expected.items():
    r = by_id[cid]
    check(f"{cid}: failed {r.failed_rows}, planted {n}, status {r.status}",
          r.failed_rows == n and r.status == "fail")

# 2. totals and percentages
check("null_email: 2000 rows examined, 2.0 percent",
      by_id["null_email"].total_rows == 2000 and by_id["null_email"].failed_pct == 2.0)
check("null_channel: 206 of 20000 is 1.03 percent",
      by_id["null_channel"].total_rows == 20000 and by_id["null_channel"].failed_pct == 1.03)
check("duplicate_national_id: 20 extra rows of 2000 is 1.0 percent",
      by_id["duplicate_national_id"].failed_pct == 1.0)

# 3. the two extra checks pass
check("row_count check passes", by_id["customer_has_rows"].status == "pass")
check("column_type check passes (decimal)", by_id["balance_is_decimal"].status == "pass")
check("column_type needs no SQL: total is the number of columns", by_id["balance_is_decimal"].total_rows == 1)

# 4. samples: limited, key first, only when something fails
r = by_id["null_email"]
check("sample is limited to 20 rows", len(r.sample_rows) == 20)
check("sample columns: key first", r.sample_columns == ["customer_id", "email"])
check("sample of orphan_account_id starts at transaction 499",
      by_id["orphan_account_id"].sample_rows[0] == [499, 900499])
check("a passing check has no sample", by_id["customer_has_rows"].sample_rows == [])
full = run_checks(engine, [c for c in pack if c.id == "null_channel"], meta, sample_limit=None)[0]
check("sample_limit=None returns every failing row", len(full.sample_rows) == 206)

# 5. column_type failing, and a list of allowed types
wrong = parse_checks({"checks": [
    {"id": "t1", "type": "column_type", "table": "core.account", "columns": ["balance", "status"],
     "params": {"expected": "integer"}},
    {"id": "t2", "type": "column_type", "table": "core.account", "columns": ["balance"],
     "params": {"expected": ["integer", "decimal"]}}]})
r1, r2 = run_checks(engine, wrong, meta)
check("column_type: 2 columns not integer -> fail with 2 of 2", r1.status == "fail" and r1.failed_rows == 2 and r1.total_rows == 2)
check("column_type: sample names the column and its type", r1.sample_rows[0] == ["balance", "decimal(18,2)", "decimal"])
check("column_type: a list of allowed types works", r2.status == "pass")
check("column_type without a scan gives an error, not a crash",
      run_check(engine, wrong[0], None).status == "error")

# 6. threshold: a small share of failures is tolerated
base = {"id": "e", "type": "not_null", "table": "core.customer", "columns": ["email"]}
tolerant, strict = parse_checks({"checks": [dict(base, threshold_pct=5), dict(base, id="e2", threshold_pct=1)]})
check("threshold 5%: 2% failing still passes (rows still counted)",
      run_check(engine, tolerant).status == "pass" and run_check(engine, tolerant).failed_rows == 40)
check("threshold 1%: 2% failing fails", run_check(engine, strict).status == "fail")

# 7. one broken check does not stop the others
broken = parse_checks({"checks": [
    {"id": "nope", "type": "not_null", "table": "core.missing_table", "columns": ["x"]},
    {"id": "off", "type": "not_null", "table": "core.customer", "columns": ["email"], "enabled": False},
    {"id": "good", "type": "not_null", "table": "core.customer", "columns": ["email"]},
    {"id": "sql", "type": "custom_sql", "params": {"sql": "SELECT account_id FROM core.account WHERE balance < 0"}}]})
b = {r.check_id: r for r in run_checks(engine, broken, meta)}
check("missing table -> status error with a message", b["nope"].status == "error" and b["nope"].error != "")
check("disabled check -> skipped", b["off"].status == "skipped")
check("the check after the broken one still ran", b["good"].status == "fail" and b["good"].failed_rows == 40)
check("custom_sql without a table: total unknown, percent unknown, still fails",
      b["sql"].status == "fail" and b["sql"].total_rows is None and b["sql"].failed_pct is None and b["sql"].failed_rows == 7)

# 8. results can be saved as JSON (dates and decimals included)
birth = by_id["future_birth_date"].to_dict()
check("result converts to JSON", json.loads(json.dumps(birth))["failed_rows"] == 6)
check("a date in a sample becomes text", isinstance(birth["sample_rows"][0][1], str))
check("duration is recorded", all(r.duration_ms >= 0 for r in results))

# 9. summary and progress callback
s = summarize(results)
check("summary: 15 fail, 2 pass, 0 error", s["fail"] == 15 and s["pass"] == 2 and s["error"] == 0 and s["checks"] == 17)
seen = []
run_checks(engine, pack[:3], meta, progress=lambda n, t, r: seen.append((n, t)))
check("progress is reported after every check", seen == [(1, 3), (2, 3), (3, 3)])

failed = 0
for label, ok in ok_list:
    failed += not ok
    print(f"{'ok  ' if ok else 'FAIL'} {label}")
print(f"\n{len(ok_list) - failed} of {len(ok_list)} passed")
raise SystemExit(1 if failed else 0)
