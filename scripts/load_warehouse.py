"""Move the clean rows of BankDemo into a warehouse (local, Azure SQL, or any database you name).

Usage: python -m scripts.load_warehouse --dry-run                      (only show what would move)
       python -m scripts.load_warehouse                                (SQL Server -> the local warehouse)
       python -m scripts.load_warehouse --source postgresql --target azure
       python -m scripts.load_warehouse --mode add                     (add new rows only, skip rows already there)

Options:
  --source mssql|postgresql|oracle   the database to read (default: the first one that answers)
  --target local|azure               the warehouse to fill (default: local)
  --mode replace|add                 rebuild the tables (default) or add only rows that are not there yet
  --severity error warning info      the checks of these severities reject rows (default: error warning)
  --max-reject-pct N                 do not move a table with more than N % rejected rows (default 50)
  --no-cascade                       keep the rows whose parent row was rejected (the warehouse may then hold orphans)
  --no-rejects                       do not write the reject tables
  --hide-sensitive                   write fingerprints instead of national ids, emails and phones
  --tables core.customer ...         only these tables (default: every BankDemo table that has a check)
  --dry-run                          read and count, write nothing

The checks are the BankDemo pack. Only the clean rows reach the warehouse; the rows that broke a check go to
the reject tables with the names of the checks. The tool reads the source with the read-only login.
"""
from __future__ import annotations

import argparse
import sys

from src.checks.definition import load_checks
from src.results.masking import default_policy
from src.warehouse.loader import (MODES, Options, default_tables, load_tables, plan_load, plan_rows, result_rows,
                                  verify_warehouse)
from src.warehouse.targets import ENV_NAMES, TargetError, open_target

PACK = "src/checks/packs/bankdemo.yml"
SEVERITIES = ("info", "warning", "error")


def table_text(rows: list[dict]) -> str:
    if not rows:
        return "(nothing)"
    heads = list(rows[0])
    cells = [[str(r[h]) for h in heads] for r in rows]
    widths = [max(len(h), *(len(c[i]) for c in cells)) for i, h in enumerate(heads)]
    line = lambda items: "  " + "  ".join(v.ljust(w) for v, w in zip(items, widths)).rstrip()    # noqa: E731
    return "\n".join([line(heads), line(["-" * w for w in widths]), *[line(c) for c in cells]])


def short(rows: list[dict]) -> list[dict]:
    """The same rows, with the list of check names replaced by how many checks there are (keeps lines short)."""
    return [{**r, "checks that reject": (f"{len(r['checks that reject'].split(', '))} checks"
                                         if r["checks that reject"] != "-" else "-")} for r in rows]


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m scripts.load_warehouse", description=__doc__.split("\n")[0])
    parser.add_argument("--source", choices=["mssql", "postgresql", "oracle"])
    parser.add_argument("--target", choices=list(ENV_NAMES), default="local")
    parser.add_argument("--mode", choices=list(MODES), default="replace")
    parser.add_argument("--severity", nargs="+", choices=SEVERITIES, default=["error", "warning"])
    parser.add_argument("--max-reject-pct", type=float, default=50.0)
    parser.add_argument("--no-cascade", action="store_true")
    parser.add_argument("--no-rejects", action="store_true")
    parser.add_argument("--hide-sensitive", action="store_true")
    parser.add_argument("--tables", nargs="+")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    from scripts.check_databases import engines_from_environment
    readers, _, skipped = engines_from_environment([args.source] if args.source else None)
    if not readers:
        print("No source database could be reached.\n" + "\n".join(f"  {line}" for line in skipped))
        return 2
    kind = args.source or next(iter(readers))
    source = readers[kind]
    options = Options(mode=args.mode, severities=tuple(args.severity), max_reject_pct=args.max_reject_pct,
                      copy_rejects=not args.no_rejects, hide_sensitive=args.hide_sensitive,
                      cascade=not args.no_cascade)
    problems = options.problems()
    if problems:
        print("; ".join(problems))
        return 2
    checks = load_checks(PACK)

    class Lab:                                   # the tables of the pack, in the shape default_tables reads
        tables = [type("T", (), {"full_name": n, "kind": "table"})
                  for n in sorted({c.table for c in checks if c.table} | {c.params["ref_table"] for c in checks
                                                                          if c.type == "referential"})]

    tables = args.tables or default_tables(Lab, checks)
    policy = default_policy() if options.hide_sensitive else None
    print(f"source: {kind} (read-only)    target: {args.target}    mode: {args.mode}    "
          f"rows rejected by: {', '.join(options.severities)}\n")
    plans = plan_load(source, checks, tables, options, policy)
    print("What would move:\n" + table_text(short(plan_rows(plans))))
    moved_off = [p for p in plans if not p.movable]
    for p in moved_off:
        print(f"  not moved: {p.table}: {p.problem}")
    if args.dry_run:
        print("\ndry run: nothing was written")
        return 0

    try:
        target = open_target(args.target)
    except TargetError as exc:
        print(f"\nCannot use the {args.target} warehouse: {exc}")
        return 2
    if target.cloud:
        print("\nThis target is in the cloud: the rows leave this computer.")
    print(f"\nwriting to {target.label} ...")
    try:
        results = load_tables(source, target.engine, plans, options, policy, source_label=f"{kind}:{PACK}")
    except RuntimeError as exc:
        print(f"Cannot write to the warehouse: {exc}")
        return 2
    print(table_text(result_rows(results)))
    proof = verify_warehouse(target.engine, plans, results, options)
    ran = [p for p in proof if p["status"] != "skipped"]
    bad = [p for p in ran if p["failing rows"] or p["status"] != "pass"]
    left = len(proof) - len(ran)
    print(f"\nthe same {len(ran)} row-level checks run on the warehouse: "
          + ("0 failing rows" if not bad else "; ".join(f"{p['check']} {p['failing rows']}" for p in bad))
          + (f"  ({left} not run: they look at columns that were hidden)" if left else ""))
    failed = [r for r in results if r.status == "failed" or (r.status == "loaded" and not r.verified)]
    print("WAREHOUSE LOAD OK" if not failed and not bad else "WAREHOUSE LOAD NEEDS A LOOK")
    return 0 if not failed and not bad else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
