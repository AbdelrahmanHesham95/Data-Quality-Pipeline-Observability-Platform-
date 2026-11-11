"""Print the SQL that the engine generates for every check, as SQL Server would run it.
Needs no database.

Usage: python -m scripts.show_sql            (all checks)
       python -m scripts.show_sql null_email (one check)
"""
import sys

from sqlalchemy.dialects import mssql

from src.checks.definition import load_checks
from src.checks.sqlgen import build_queries

wanted = sys.argv[1:]
for check in load_checks("src/checks/packs/bankdemo.yml"):
    if wanted and check.id not in wanted:
        continue
    queries = build_queries(check)
    print(f"-- {check.id}: {check.description}")
    if queries is None:
        print("-- (answered from the scan, no SQL)\n")
        continue
    for label, stmt in (("failed", queries.failed), ("sample", queries.sample)):
        if stmt is None:
            continue
        sql = str(stmt.compile(dialect=mssql.dialect(), compile_kwargs={"literal_binds": True}))
        print(f"-- {label}")
        print(" ".join(sql.split()))
    print()
