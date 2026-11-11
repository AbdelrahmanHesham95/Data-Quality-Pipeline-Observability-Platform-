"""Scan BankDemo (portable parts plus SQL Server extras) and print the extras.

Usage: python -m scripts.scan_extras
"""
import os

from src.connectors.mssql import make_engine
from src.inspector.scan import scan

meta = scan(make_engine(), os.environ["MSSQL_DB"])

print(meta.version)
print(f"scanned at {meta.scanned_at}\n")

print("routines")
for r in meta.routines:
    print(f"  {r.kind:<9} {r.schema}.{r.name}")
print("triggers")
for t in meta.triggers:
    print(f"  {t.schema}.{t.name} on {t.table_schema}.{t.table_name}")
print("sequences")
for s in meta.sequences:
    print(f"  {s.schema}.{s.name}  {s.data_type}  start={s.start_value}  step={s.increment}")

print("\ncheck constraints")
for t in meta.tables:
    for c in t.check_constraints:
        print(f"  {t.full_name}  {c.name}: {c.definition}")
print("unique constraints")
for t in meta.tables:
    for u in t.unique_constraints:
        print(f"  {t.full_name}  ({', '.join(u)})")

print("\ncomments")
for t in meta.tables:
    if t.comment:
        print(f"  {t.full_name}: {t.comment}")
    for c in t.columns:
        if c.comment:
            print(f"  {t.full_name}.{c.name}: {c.comment}")

print("\nrow counts (from the catalog)")
for t in meta.tables:
    if t.kind == "table":
        print(f"  {t.full_name:<20} {t.row_count:>8}")

acc = meta.table("core.account")
print(f"\ncore.account: unique constraints={len(acc.unique_constraints)} "
      f"indexes={len(acc.indexes)}")
