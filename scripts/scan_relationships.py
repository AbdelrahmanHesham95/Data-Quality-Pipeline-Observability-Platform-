"""Scan BankDemo and list declared and inferred relationships.

Usage: python -m scripts.scan_relationships
"""
import os

from src.connectors.mssql import make_engine
from src.inspector.scan import scan

meta = scan(make_engine(), os.environ["MSSQL_DB"])

for declared, title in ((True, "declared by the database"),
                        (False, "inferred by the tool")):
    rels = [r for r in meta.relationships if r.declared == declared]
    print(f"{title} ({len(rels)})")
    for r in rels:
        print(f"  {r.from_table}.{', '.join(r.from_columns)} -> "
              f"{r.to_table}.{', '.join(r.to_columns)}   confidence {r.confidence:.2f}")
        print(f"      {r.evidence}")
    print()
