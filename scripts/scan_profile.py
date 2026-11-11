"""Scan BankDemo with data profiling and print the profile of every column.

Usage: python -m scripts.scan_profile
"""
import os

from src.connectors.mssql import make_engine
from src.inspector.scan import scan

meta = scan(make_engine(), os.environ["MSSQL_DB"], profile=True)

for t in meta.tables:
    if t.kind != "table":
        continue
    print(f"\n{t.full_name}  ({t.row_count} rows)")
    print(f"  {'column':<18} {'nulls':>6} {'null %':>7} {'distinct':>9}  min .. max")
    for c in t.columns:
        p = c.profile
        rng = f"{p.min_value} .. {p.max_value}" if p.min_value is not None else ""
        print(f"  {c.name:<18} {p.null_count:>6} {p.null_pct:>7.2f} {p.distinct if p.distinct is not None else '-':>9}  {rng}")
        if p.top_values:
            top = ", ".join(f"{v} ({n})" for v, n in p.top_values)
            print(f"  {'':<18} top: {top}")
