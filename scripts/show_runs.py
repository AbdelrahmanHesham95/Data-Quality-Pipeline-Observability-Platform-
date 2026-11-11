"""List the saved runs of one place, or show one run in detail.

Usage: python -m scripts.show_runs checked                 (list runs)
       python -m scripts.show_runs local <run id>           (show one run)
"""
import sys

from src.connectors.mssql import make_engine
from src.results.locations import build_store, parse_location

if len(sys.argv) < 2:
    raise SystemExit("give a place: checked, local, url:..., env:NAME")
store = build_store(parse_location(sys.argv[1]), checked_engine=make_engine())   # reading needs no write login

if len(sys.argv) == 2:
    print(f"{'run id':<38}{'started (UTC)':<21}{'database':<12}{'checks':>7}{'fail':>6}{'failing rows':>14}")
    for r in store.list_runs():
        print(f"{r['run_id']:<38}{str(r['started_at']):<21}{r['database_name']:<12}"
              f"{r['checks_total']:>7}{r['checks_failed']:>6}{r['failed_rows_total']:>14}")
else:
    for r in store.get_results(sys.argv[2]):
        print(f"{r['check_id']:<46}{r['status']:<8}{r['failed_rows']:>6} of {r['total_rows'] if r['total_rows'] is not None else '-'}")
