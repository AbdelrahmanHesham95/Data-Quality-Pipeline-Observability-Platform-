"""Run the BankDemo check pack and save the result to one or more places.

Places:  checked   the dq schema inside BankDemo (through the dq_writer login)
         local     the tool's own Postgres
         url:...   any other database, for example  url:sqlite:////app/output/dq_results.db
         env:NAME  a SQLAlchemy URL kept in an environment variable

Usage: python -m scripts.run_and_save                      (checked + local)
       python -m scripts.run_and_save checked local url:sqlite:////app/output/dq_results.db

A sample of the bad rows is saved with each failing check. Sensitive columns
(national ids, emails, phones ...) are hidden first: see src/results/masking.py.
"""
import os
import sys

from src.checks.definition import load_checks
from src.checks.runner import run_checks, summarize
from src.connectors.mssql import make_engine, make_writer_engine
from src.inspector.scan import scan
from src.results.masking import default_policy, mask_sample
from src.results.locations import build_store, parse_location, save_everywhere
from src.results.store import RunInfo

specs = sys.argv[1:] or ["checked", "local"]
policy = default_policy()                   # hides sensitive columns before anything is saved

stores = {}
for spec in specs:
    location = parse_location(spec)
    stores[location.label] = build_store(location, checked_engine=make_writer_engine(),
                                         sample_filter=mask_sample(policy))

database = os.environ["MSSQL_DB"]
engine = make_engine()                       # the checks themselves use the read-only login
meta = scan(engine, database)
run = RunInfo(database_name=database, dialect=engine.dialect.name, pack_name="bankdemo")
results = run_checks(engine, load_checks("src/checks/packs/bankdemo.yml"), meta)
s = summarize(results)
print(f"ran {s['checks']} checks: {s['pass']} pass, {s['fail']} fail, {s['failed_rows']} failing rows\n")

outcome = save_everywhere(stores, run, results)
print(f"run id {run.run_id}\n")
for label, problem in outcome.items():
    if problem:
        print(f"  FAILED  {label}\n          {problem}")
        continue
    saved = stores[label].get_run(run.run_id)
    count = len(stores[label].get_results(run.run_id))
    print(f"  saved   {label:<28} {count} results, run says {saved['checks_failed']} failed "
          f"and {saved['failed_rows_total']} failing rows")
