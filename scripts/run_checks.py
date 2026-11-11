"""Run a check pack on BankDemo and print one line per check.

Usage: python -m scripts.run_checks
       python -m scripts.run_checks null_email invalid_email_format   (only these)
"""
import os
import sys

from src.checks.definition import load_checks
from src.checks.runner import run_checks, summarize
from src.connectors.mssql import make_engine
from src.inspector.scan import scan

engine = make_engine()
checks = load_checks("src/checks/packs/bankdemo.yml")
if sys.argv[1:]:
    checks = [c for c in checks if c.id in sys.argv[1:]]

meta = scan(engine, os.environ["MSSQL_DB"])          # needed for column_type checks
results = run_checks(engine, checks, meta)

print(f"{'check':<24}{'status':<9}{'total':>8}{'failed':>8}{'pct':>8}  {'ms':>5}")
for r in results:
    total = "-" if r.total_rows is None else r.total_rows
    pct = "-" if r.failed_pct is None else f"{r.failed_pct:.2f}"
    print(f"{r.check_id:<24}{r.status:<9}{total:>8}{r.failed_rows:>8}{pct:>8}  {r.duration_ms:>5}")
    if r.error:
        print(f"    error: {r.error}")

s = summarize(results)
print(f"\n{s['checks']} checks: {s['pass']} pass, {s['fail']} fail, "
      f"{s['error']} error, {s['skipped']} skipped; {s['failed_rows']} failing rows in total")
