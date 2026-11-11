"""Self-test for the report, JSON and Excel export, on a throw-away SQLite database.
Needs no SQL Server.

Usage: python -m scripts.check_report
"""
import json
import tempfile
from pathlib import Path

from openpyxl import load_workbook
from sqlalchemy import create_engine, text

from src.inspector.report import format_report, save_excel, save_json
from src.inspector.scan import scan

engine = create_engine("sqlite://")
with engine.begin() as c:
    c.execute(text("CREATE TABLE customer (customer_id INTEGER PRIMARY KEY, email VARCHAR(30))"))
    c.execute(text("CREATE TABLE orders (order_id INTEGER PRIMARY KEY, customer_id INTEGER)"))
    c.execute(text("INSERT INTO customer VALUES (1,'a@x.com'),(2,NULL)"))
    c.execute(text("INSERT INTO orders VALUES (1,1),(2,2),(3,1)"))

meta = scan(engine, "selftest", profile=True)
out = Path(tempfile.mkdtemp())
save_json(meta, out / "s.json")
save_excel(meta, out / "s.xlsx")
report = format_report(meta)

loaded = json.loads((out / "s.json").read_text(encoding="utf-8"))
wb = load_workbook(out / "s.xlsx")
cols = list(wb["Columns"].values)

checks = [
    ("JSON file has the tables", len(loaded["tables"]) == 2),
    ("JSON keeps the profile", loaded["tables"][0]["columns"][1]["profile"]["null_count"] == 1),
    ("Excel has 4 sheets", wb.sheetnames == ["Tables", "Columns", "Relationships", "Objects"]),
    ("Excel Columns sheet: header + 4 rows", len(cols) == 5),
    ("Excel shows the inferred relationship",
     any(r[4] == "inferred" for r in list(wb["Relationships"].values)[1:])),
    ("report mentions the tables", "TABLE main.customer" in report and "TABLE main.orders" in report),
    ("report shows null percentage", "nulls 50.00%" in report),
    ("report lists the inferred relationship", "[inferred" in report),
]
failed = 0
for label, ok in checks:
    failed += not ok
    print(f"{'ok  ' if ok else 'FAIL'} {label}")
print(f"\n{len(checks) - failed} of {len(checks)} passed")
raise SystemExit(1 if failed else 0)
