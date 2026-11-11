"""Scan BankDemo, suggest checks, and save them as a check pack you can edit.

Writes output/bankdemo_suggested.yml and prints what was suggested and why.
Then compares the suggestions with the planted defects in lab.answer_key.

Usage: python -m scripts.suggest_checks
"""
import os
from collections import Counter

from sqlalchemy import text

from src.checks.definition import load_checks
from src.checks.suggest import signature, suggest_checks, to_yaml
from src.connectors.mssql import make_engine
from src.inspector.scan import scan

engine = make_engine()
meta = scan(engine, os.environ["MSSQL_DB"], profile=True)     # profiling gives the data-based suggestions
suggestions = suggest_checks(meta)

with open("output/bankdemo_suggested.yml", "w", encoding="utf-8") as f:
    f.write(to_yaml(suggestions, pack="bankdemo_suggested"))

print(f"{'suggested check':<52}{'type':<17}{'based on'}")
for s in suggestions:
    print(f"{s.check.id:<52}{s.check.type:<17}{s.basis}")
print()
for kind, n in sorted(Counter(s.check.type for s in suggestions).items()):
    print(f"  {kind:<17}{n}")
print(f"\n{len(suggestions)} suggestions saved to output/bankdemo_suggested.yml")

# Did the suggestions cover every planted defect?
with engine.connect() as conn:
    planted = {r[0] for r in conn.execute(text("SELECT check_name FROM lab.answer_key"))}
wanted = {c.id: signature(c) for c in load_checks("src/checks/packs/bankdemo.yml") if c.id in planted}
have = {signature(s.check) for s in suggestions}
missed = [cid for cid, sig in wanted.items() if sig not in have]
print(f"\nplanted defects covered by a suggestion: {len(wanted) - len(missed)} of {len(wanted)}")
for cid in missed:
    print(f"  NOT covered: {cid}")
