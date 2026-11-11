"""Scan BankDemo and show every column with its native and generic type.

Usage: python -m scripts.scan_types
"""
import os
from collections import Counter

from src.connectors.mssql import make_engine
from src.inspector.scan import scan

meta = scan(make_engine(), os.environ["MSSQL_DB"])

counts = Counter()
for t in meta.tables:
    if t.kind != "table":
        continue
    print(t.full_name)
    for c in t.columns:
        counts[c.generic_type] += 1
        print(f"  {c.name:<20} {c.native_type:<16} -> {c.generic_type}")

print("\ncolumns per generic type")
for name, n in sorted(counts.items()):
    print(f"  {name:<10} {n}")
