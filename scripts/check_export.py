"""Self-test for the Excel export of bad rows, on SQLite. Needs no SQL Server.

Usage: python -m scripts.check_export
"""
import os
import re
import tempfile

from openpyxl import load_workbook
from sqlalchemy import create_engine, text
from sqlalchemy.pool import StaticPool

from src.checks.definition import load_checks, parse_checks
from src.checks.runner import run_checks
from src.checks.sample_db import make_minibank
from src.checks.suggest import suggest_checks
from src.inspector.scan import scan
from src.results.export import export_bad_rows
from src.results.masking import MaskPolicy
from src.results.store import RunInfo

results_list = []


def check(label, ok):
    results_list.append((label, bool(ok)))


engine = make_minibank()
pack = load_checks("src/checks/packs/bankdemo.yml")
results = run_checks(engine, pack)
run = RunInfo(database_name="BankDemo", dialect="mssql", pack_name="bankdemo")
with engine.connect() as c:
    all_ids = {r[0] for r in c.execute(text("SELECT national_id FROM core.customer")) if r[0]}
    expected = dict(c.execute(text("SELECT check_name, expected_count FROM lab.answer_key")).all())

with tempfile.TemporaryDirectory() as folder:
    # ---- 1. masked export
    path = os.path.join(folder, "bad.xlsx")
    info = export_bad_rows(engine, pack, results, path, MaskPolicy(salt="s"), run)
    wb = load_workbook(path)
    failing = list(expected)
    check("one sheet per failing check plus a Summary (16 sheets)", wb.sheetnames[0] == "Summary" and len(wb.sheetnames) == 16)
    check("passing checks get no sheet", "customer_has_rows" not in wb.sheetnames and "balance_is_decimal" not in wb.sheetnames)
    counts = {n: wb[n].max_row - 1 for n in wb.sheetnames[1:]}
    check("every sheet lists every bad row (key + columns, all rows)",
          all(counts[n] == (40 if n == "duplicate_national_id" else expected[n]) for n in failing))
    check("the export reports what it listed", info["listed"]["null_channel"] == 206 and info["cut"] == [])
    header = [c.value for c in wb["orphan_account_id"][1]]
    check("the key column comes first", header == ["transaction_id", "account_id"])
    cells = [str(c.value) for n in wb.sheetnames for row in wb[n].iter_rows() for c in row if c.value is not None]
    check("no national id appears anywhere in the masked workbook",
          not any(i in " ".join(cells) for i in all_ids) and not re.search(r"\d{14}", " ".join(cells)))
    check("hashed ids are there instead", wb["duplicate_national_id"]["B2"].value.startswith("h:"))
    s = {r[0].value: [c.value for c in r] for r in wb["Summary"].iter_rows(min_row=5)}
    check("Summary: duplicate_national_id says 20 failed, 40 rows listed",
          s["duplicate_national_id"][7] == 20 and s["duplicate_national_id"][9] == 40)
    check("Summary: the hidden column is named", "national_id (hash)" in s["duplicate_national_id"][10])
    check("Summary: a passing check shows 0 rows listed", s["customer_has_rows"][5] == "pass" and s["customer_has_rows"][9] == 0)
    check("Summary names the run", "BankDemo" in wb["Summary"]["A2"].value and run.run_id in wb["Summary"]["A2"].value)

    # ---- 2. clear export is explicit
    clear = os.path.join(folder, "clear.xlsx")
    export_bad_rows(engine, pack, results, clear, None, run)
    wc = load_workbook(clear)
    check("policy=None writes the real values and says so",
          wc["duplicate_national_id"]["B2"].value in all_ids and "REAL VALUES" in wc["Summary"]["A1"].value)

    # ---- 3. very long check ids and a row cap
    meta = scan(engine, "mini", profile=True)
    sug = suggest_checks(meta)
    sug_results = run_checks(engine, [x.check for x in sug], meta)
    long_path = os.path.join(folder, "long.xlsx")
    export_bad_rows(engine, [x.check for x in sug], sug_results, long_path, MaskPolicy(salt="s"), run)
    names = load_workbook(long_path).sheetnames
    check("sheet names are cut to 31 characters and stay unique", all(len(n) <= 31 for n in names) and len(set(n.lower() for n in names)) == len(names))
    capped = os.path.join(folder, "capped.xlsx")
    info = export_bad_rows(engine, pack, results, capped, MaskPolicy(salt="s"), run, max_rows=10)
    wcap = load_workbook(capped)
    check("a row cap cuts the sheet and the Summary says so",
          wcap["null_channel"].max_row == 11 and info["cut"].count("null_channel") == 1
          and any("first 10" in str(r[11].value) for r in wcap["Summary"].iter_rows(min_row=5) if r[0].value == "null_channel"))

    # ---- 4. safe writing of odd values, and other check kinds
    odd = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    with odd.begin() as c:
        c.execute(text("CREATE TABLE t (id INTEGER PRIMARY KEY, name TEXT)"))
        c.execute(text("INSERT INTO t VALUES (1, '=1+1'), (2, 'a' || char(1) || 'b'), (3, NULL), (4, 'ok x')"))
    # '%ok%' fails rows 1, 2 (not null, no match); row 3 is NULL
    odd_checks = parse_checks({"checks": [
        {"id": "needs_ok", "type": "pattern", "table": "main.t", "columns": ["name"], "params": {"like": "%ok%"}},
        {"id": "too_small", "type": "row_count", "table": "main.t", "params": {"min": 100}},
        {"id": "types", "type": "column_type", "table": "main.t", "columns": ["name"], "params": {"expected": "integer"}}]})
    from src.inspector.model import Column, DatabaseMeta, Table
    odd_meta = DatabaseMeta("odd", "sqlite", tables=[Table("main", "t", columns=[Column("name", "text", "string")])])
    odd_results = run_checks(odd, odd_checks, odd_meta)
    p = os.path.join(folder, "odd.xlsx")
    export_bad_rows(odd, odd_checks, odd_results, p, MaskPolicy(salt="s"), run)
    wo = load_workbook(p)
    cell = wo["needs_ok"]["B2"]
    check("text that starts with = stays text (cannot run as a formula)", cell.value == "=1+1" and cell.data_type == "s")
    check("control characters are removed", wo["needs_ok"]["B3"].value == "ab")
    check("a failing row_count check has a Summary line but no sheet", "too_small" not in wo.sheetnames
          and any(r[0].value == "too_small" and r[5].value == "fail" for r in wo["Summary"].iter_rows(min_row=5)))
    check("a failing column_type check lists the column and its type", wo["types"]["A2"].value == "name" and wo["types"]["C2"].value == "string")

failed = 0
for label, ok in results_list:
    failed += not ok
    print(f"{'ok  ' if ok else 'FAIL'} {label}")
print(f"\n{len(results_list) - failed} of {len(results_list)} passed")
raise SystemExit(1 if failed else 0)
