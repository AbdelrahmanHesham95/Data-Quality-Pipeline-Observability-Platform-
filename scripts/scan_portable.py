"""Scan the BankDemo database and print what the portable reader finds.

Usage: python -m scripts.scan_portable
"""
import os

from src.connectors.mssql import make_engine
from src.inspector.portable import read_portable

meta = read_portable(make_engine(), os.environ["MSSQL_DB"])

tables = [t for t in meta.tables if t.kind == "table"]
views = [t for t in meta.tables if t.kind == "view"]
print(f"database: {meta.name} ({meta.dialect})")
print(f"schemas : {', '.join(meta.schemas)}")
print(f"tables  : {len(tables)}   views: {len(views)}   "
      f"declared relationships: {len(meta.relationships)}")
print()
for t in meta.tables:
    pk = ",".join(t.primary_key) or "-"
    print(f"  {t.kind:<5} {t.full_name:<22} {len(t.columns):>2} columns  pk={pk}  "
          f"fks={len(t.foreign_keys)}  unique={len(t.unique_constraints)}  "
          f"indexes={len(t.indexes)}")
print()
print("declared relationships")
for r in meta.relationships:
    print(f"  {r.from_table} ({', '.join(r.from_columns)}) -> "
          f"{r.to_table} ({', '.join(r.to_columns)})")
