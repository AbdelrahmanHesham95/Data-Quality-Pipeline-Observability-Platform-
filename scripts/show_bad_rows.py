"""Show the rows that break one check on BankDemo.

Usage: python -m scripts.show_bad_rows null_email          (first 20 rows)
       python -m scripts.show_bad_rows null_email 5        (first 5 rows)
       python -m scripts.show_bad_rows null_email all      (every row, saved as a CSV file)
"""
import csv
import sys

from src.checks.definition import load_checks
from src.checks.rows import fetch_bad_rows
from src.connectors.mssql import make_engine

if len(sys.argv) < 2:
    raise SystemExit("give a check id, for example: python -m scripts.show_bad_rows null_email")

checks = {c.id: c for c in load_checks("src/checks/packs/bankdemo.yml")}
check = checks.get(sys.argv[1])
if check is None:
    raise SystemExit(f"unknown check '{sys.argv[1]}'. Choose from: {', '.join(checks)}")

mode = sys.argv[2] if len(sys.argv) > 2 else "20"
limit = None if mode == "all" else int(mode)
columns, rows = fetch_bad_rows(make_engine(), check, limit=limit)

print(f"{check.id}: {check.description}")
print(f"{len(rows)} row(s) shown from {check.table}\n")
print("  " + "  ".join(f"{c:<22}" for c in columns))
for row in rows[:20]:
    print("  " + "  ".join(f"{str(v):<22}" for v in row))
if len(rows) > 20:
    print(f"  ... and {len(rows) - 20} more")

if mode == "all":
    path = f"output/bad_rows_{check.id}.csv"
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(columns)
        writer.writerows(rows)
    print(f"\nall {len(rows)} rows saved to {path}")
