"""Run the BankDemo check pack and export EVERY bad row to an Excel file.

Sensitive columns (national ids, emails ...) are hidden unless you ask otherwise.

Usage: python -m scripts.export_bad_rows            -> output/bankdemo_bad_rows.xlsx (hidden)
       python -m scripts.export_bad_rows --clear    -> real values, for your own use only
"""
import os
import sys

from src.checks.definition import load_checks
from src.checks.runner import run_checks
from src.connectors.mssql import make_engine
from src.inspector.scan import scan
from src.results.export import export_bad_rows
from src.results.masking import default_policy
from src.results.store import RunInfo

clear = "--clear" in sys.argv
database = os.environ["MSSQL_DB"]
engine = make_engine()
checks = load_checks("src/checks/packs/bankdemo.yml")
results = run_checks(engine, checks, scan(engine, database))
run = RunInfo(database_name=database, dialect=engine.dialect.name, pack_name="bankdemo")

path = "output/bankdemo_bad_rows_clear.xlsx" if clear else "output/bankdemo_bad_rows.xlsx"
info = export_bad_rows(engine, checks, results, path, None if clear else default_policy(), run)
print(f"saved {path}")
for check_id, rows in info["listed"].items():
    print(f"  {check_id:<26}{rows:>6} rows")
print("\nreal values are in this file: do not share it" if clear else "\nsensitive columns are hidden in this file")
