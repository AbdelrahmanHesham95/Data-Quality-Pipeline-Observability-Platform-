"""Suggest fixes for the checks that fail on BankDemo, and write them as SQL scripts. Nothing is changed in the database.

Usage: python -m scripts.show_fixes                             the failing checks and the fixes offered for each
       python -m scripts.show_fixes null_email                  the fixes for one check, with the SQL of each
       python -m scripts.show_fixes null_email set_value n/a    write that fix as a script: output/fixes/fix_null_email.sql
       python -m scripts.show_fixes all clamp                   write the 'clamp' fix of every check that offers it, as ONE script

Add --db postgresql or --db oracle to look at another database (default: mssql, SQL Server).
The script previews the rows, runs the change in a transaction and ends with ROLLBACK.
You read the row count, change the last word to COMMIT, and run it yourself.
"""
import argparse
import os

from src.checks.definition import load_checks
from src.checks.runner import run_checks
from src.fixes.suggest import combined_script, make_script, primary_keys_of, suggest_fixes
from src.inspector.scan import scan

parser = argparse.ArgumentParser()
parser.add_argument("check", nargs="?", help="a check id, or 'all'")
parser.add_argument("option", nargs="?", help="the fix: set_value, set_null, delete, clamp, flip_sign, swap, ...")
parser.add_argument("value", nargs="?", help="the value to write, for set_value")
parser.add_argument("--db", choices=["mssql", "postgresql", "oracle"], default="mssql")
args = parser.parse_args()

if args.db == "mssql":
    from src.connectors.mssql import make_engine
elif args.db == "postgresql":
    from src.connectors.postgres import make_engine
else:
    from src.connectors.oracle import make_engine

engine = make_engine()
checks = load_checks("src/checks/packs/bankdemo.yml")
meta = scan(engine, "bankdemo", profile=False)
results = run_checks(engine, checks, meta)
keys = primary_keys_of(engine, checks)
values = {args.check: {"set_value": args.value}} if args.value is not None and args.check not in (None, "all") else {}
suggestions = suggest_fixes(checks, results, args.db, keys, meta, values)
if not suggestions:
    raise SystemExit("No check fails, so there is nothing to fix.")
by_id = {s.check_id: s for s in suggestions}

if args.check is None:
    print(f"{len(suggestions)} checks fail on {args.db}. The fixes offered:\n")
    for s in suggestions:
        print(f"  {s.check_id:<26} {s.failed_rows:>6,} rows   " + ", ".join(o.key for o in s.options))
    print("\nLook at one: python -m scripts.show_fixes <check id>")
    raise SystemExit(0)

os.makedirs("output/fixes", exist_ok=True)
if args.check == "all":
    if not args.option:
        raise SystemExit("name the fix to use, for example: python -m scripts.show_fixes all set_null")
    picked = [(s, s.option(args.option)) for s in suggestions if s.option(args.option) and s.option(args.option).statement]
    if not picked:
        raise SystemExit(f"no failing check has a fix called '{args.option}' that can be written")
    path = f"output/fixes/fixes_{args.option}.sql"
    with open(path, "w", encoding="utf-8") as f:
        f.write(combined_script(picked, args.db))
    print(f"{len(picked)} fixes written to {path}: " + ", ".join(s.check_id for s, _ in picked))
    raise SystemExit(0)

s = by_id.get(args.check)
if s is None:
    raise SystemExit(f"'{args.check}' does not fail (or does not exist). Failing checks: {', '.join(by_id)}")
if args.option is None:
    print(f"{s.check_id}: {s.summary}\n")
    for o in s.options:
        print(f"  [{o.key}]  {o.title}   (risk: {o.risk})")
        print(f"      {o.explanation}")
        if o.statement:
            print("      " + o.statement.replace("\n", "\n      ") + "\n")
        elif o.needs_value:
            print("      (give a value: python -m scripts.show_fixes " + s.check_id + " " + o.key + " <value>)\n")
    for note in s.notes:
        print("  note: " + note)
    raise SystemExit(0)

option = s.option(args.option)
if option is None:
    raise SystemExit(f"'{args.option}' is not offered for this check. Choose from: {', '.join(o.key for o in s.options)}")
if not option.statement:
    raise SystemExit(f"'{args.option}' has no SQL yet: " + option.explanation)
path = f"output/fixes/fix_{s.check_id}.sql"
with open(path, "w", encoding="utf-8") as f:
    f.write(make_script(s, option, args.db))
print(f"written to {path}  ({option.changes:,} rows would change). Read it, then run it in your own SQL tool.")
