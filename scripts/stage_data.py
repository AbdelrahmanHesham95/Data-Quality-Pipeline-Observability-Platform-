"""Stage the data of a source database, check it there, and move it on (clean rows or all rows, with transformations).

Usage: python -m scripts.stage_data stage                          copy the BankDemo tables, as they are, into staging
       python -m scripts.stage_data stage --dry-run                only show what would be copied
       python -m scripts.stage_data check                          run the checks on the staging copy
       python -m scripts.stage_data move --dry-run                 which rows are clean and which are rejected
       python -m scripts.stage_data move                           move the clean rows (bad rows go to reject tables)
       python -m scripts.stage_data move --scope all               move every row, bad rows marked in dq_reject_reason
       python -m scripts.stage_data move --transforms src/staging/packs/bankdemo_transforms.yml
       python -m scripts.stage_data all                            stage, check and move in one go

Options (not every command uses every one):
  --source mssql|postgresql|oracle   the database to read (default: the first one that answers)
  --staging local|azure              the database that holds the staging copy (default: local)
  --target local|azure|staging       where the moved data goes (default: the same database as staging)
  --tables core.customer ...         only these tables (default: every BankDemo table that has a check)
  --scope clean|all                  move only the clean rows, or all rows (default: clean)
  --transforms FILE                  a transformation file to apply while moving (default: none)
  --severity error warning info      the checks of these severities reject a row (default: error warning)
  --max-reject-pct N                 do not move a table with more than N % rejected rows (default 50)
  --no-cascade                       keep the rows whose parent row was rejected
  --no-rejects                       do not write the reject tables (scope clean)
  --dry-run                          read and count, write nothing

Staging lives in the schema stg. The moved data goes to the schemas curated (the rows), curated_reject (the rejected
rows) and dq_load (the log), so the clean schema of the Phase 9 warehouse is left alone. The source is only read.
"""
from __future__ import annotations

import argparse
import sys

from scripts.load_warehouse import PACK, SEVERITIES, table_text
from src.checks.definition import load_checks
from src.staging.mover import (SCOPES, MoveOptions, move_plan_rows, move_result_rows, move_tables, plan_move,
                               verify_move)
from src.staging.stage import (StageOptions, plan_stage, run_staging_checks, stage_plan_rows, stage_result_rows,
                               stage_tables, staged_tables)
from src.staging.transform import TransformError, load_transforms
from src.warehouse.loader import default_tables
from src.warehouse.targets import ENV_NAMES, TargetError, open_target

CURATED = {"clean_schema": "curated", "reject_schema": "curated_reject"}


def short(rows: list[dict]) -> list[dict]:
    return [{**r, "checks that reject": (f"{len(r['checks that reject'].split(', '))} checks"
                                         if r.get("checks that reject", "-") != "-" else "-")}
            if "checks that reject" in r else r for r in rows]


def open_staging(name: str):
    try:
        return open_target(name)
    except TargetError as exc:
        print(f"Cannot use the {name} database for staging: {exc}")
        return None


def do_stage(args, checks) -> int:
    from scripts.check_databases import engines_from_environment
    readers, _, skipped = engines_from_environment([args.source] if args.source else None)
    if not readers:
        print("No source database could be reached.\n" + "\n".join(f"  {line}" for line in skipped))
        return 2
    kind = args.source or next(iter(readers))
    source = readers[kind]

    class Lab:                                   # the tables of the pack, in the shape default_tables reads
        tables = [type("T", (), {"full_name": n, "kind": "table"})
                  for n in sorted({c.table for c in checks if c.table} | {c.params["ref_table"] for c in checks
                                                                          if c.type == "referential"})]

    tables = args.tables or default_tables(Lab, checks)
    options = StageOptions()
    plans = plan_stage(source, tables, options)
    print(f"source: {kind} (read-only)    staging: {args.staging}    schema: {options.stage_schema}\n")
    print("What would be copied:\n" + table_text(stage_plan_rows(plans)))
    if args.dry_run:
        print("\ndry run: nothing was written")
        return 0
    staging = open_staging(args.staging)
    if staging is None:
        return 2
    if staging.cloud:
        print("\nThis staging database is in the cloud: the rows leave this computer.")
    print(f"\ncopying into {staging.label} ...")
    try:
        results = stage_tables(source, staging.engine, plans, options, source_label=f"{kind}:{PACK}")
    except RuntimeError as exc:
        print(f"Cannot write to the staging database: {exc}")
        return 2
    print(table_text(stage_result_rows(results)))
    failed = [r for r in results if r.status == "failed" or (r.status == "staged" and not r.verified)]
    print("STAGING OK" if not failed else "STAGING NEEDS A LOOK")
    return 0 if not failed else 1


def do_check(args, checks, staging) -> int:
    staged = staged_tables(staging.engine, StageOptions())
    if not staged:
        print("Nothing is staged yet. Run: python -m scripts.stage_data stage")
        return 2
    results, left_out, _ = run_staging_checks(staging.engine, checks, staged)
    rows = [{"check": r.check_id, "table": r.table, "severity": r.severity, "status": r.status,
             "rows examined": r.total_rows if r.total_rows is not None else "-", "failing rows": r.failed_rows,
             "note": r.error} for r in results]
    print(f"The checks run on the staging copy ({len(staged)} tables):\n" + table_text(rows))
    for check_id, why in left_out:
        print(f"  not run: {check_id}: {why}")
    failing = [r for r in results if r.status == "fail"]
    errors = [r for r in results if r.status == "error"]
    print(f"\n{len(results)} checks: {sum(r.status == 'pass' for r in results)} pass, {len(failing)} fail, "
          f"{len(errors)} could not run")
    print("STAGING CHECKS DONE" if not errors else "STAGING CHECKS NEED A LOOK")
    return 0 if not errors else 1


def do_move(args, checks, staging) -> int:
    staged = staged_tables(staging.engine, StageOptions())
    if args.tables:
        staged = {k: v for k, v in staged.items() if k in args.tables}
    if not staged:
        print("Nothing is staged yet. Run: python -m scripts.stage_data stage")
        return 2
    options = MoveOptions(scope=args.scope, severities=tuple(args.severity), max_reject_pct=args.max_reject_pct,
                          copy_rejects=not args.no_rejects, cascade=not args.no_cascade, **CURATED)
    problems = options.problems()
    if problems:
        print("; ".join(problems))
        return 2
    transforms = {}
    if args.transforms:
        try:
            transforms = load_transforms(args.transforms)
        except TransformError as exc:
            print(f"The transformation file cannot be used: {exc}")
            return 2
    move = plan_move(staging.engine, checks, staged, options)
    print(f"staging: {args.staging}    scope: {args.scope}    rows rejected by: {', '.join(options.severities)}\n")
    print("What would move:\n" + table_text(short(move_plan_rows(move))))
    for p in move.plans:
        if not p.movable:
            print(f"  not moved: {move.original[p.table]}: {p.problem}")
    for check_id, why in move.left_out:
        print(f"  check not used: {check_id}: {why}")
    if args.dry_run:
        print("\ndry run: nothing was written")
        return 0
    if args.target in ("staging", args.staging):
        target = staging
    else:
        try:
            target = open_target(args.target)
        except TargetError as exc:
            print(f"\nCannot use the {args.target} database as the target: {exc}")
            return 2
    if target.cloud:
        print("\nThis target is in the cloud: the rows leave this computer.")
    print(f"\nwriting to {target.label}: schemas {options.clean_schema}, {options.reject_schema}, {options.log_schema} ...")
    try:
        results, made = move_tables(staging.engine, target.engine, move, options, transforms, label=f"staging:{PACK}")
    except RuntimeError as exc:
        print(f"Cannot write to the target: {exc}")
        return 2
    print(table_text(move_result_rows(results)))
    for table, prepared in made.items():
        if prepared.lines and not prepared.problems:
            print(f"  changes on {table}: " + "; ".join(prepared.lines))
    proof = verify_move(target.engine, move, results, options, made)
    ran = [p for p in proof if p["status"] != "skipped"]
    bad = [p for p in ran if p["failing rows"] or p["status"] != "pass"]
    left = len(proof) - len(ran)
    print(f"\nthe proof: {len(ran)} look-ups on the target: "
          + ("everything as expected" if not bad else "; ".join(f"{p['check']} {p['table']} {p['failing rows']}" for p in bad))
          + (f"  ({left} checks not run: a transformation changed or dropped their columns)" if left else ""))
    failed = [r for r in results if r.status == "failed" or (r.status == "loaded" and not r.verified)]
    print("MOVE OK" if not failed and not bad else "MOVE NEEDS A LOOK")
    return 0 if not failed and not bad else 1


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m scripts.stage_data", description=__doc__.split("\n")[0])
    parser.add_argument("command", choices=["stage", "check", "move", "all"])
    parser.add_argument("--source", choices=["mssql", "postgresql", "oracle"])
    parser.add_argument("--staging", choices=list(ENV_NAMES), default="local")
    parser.add_argument("--target", choices=[*ENV_NAMES, "staging"], default="staging")
    parser.add_argument("--tables", nargs="+")
    parser.add_argument("--scope", choices=list(SCOPES), default="clean")
    parser.add_argument("--transforms")
    parser.add_argument("--severity", nargs="+", choices=SEVERITIES, default=["error", "warning"])
    parser.add_argument("--max-reject-pct", type=float, default=50.0)
    parser.add_argument("--no-cascade", action="store_true")
    parser.add_argument("--no-rejects", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    checks = load_checks(PACK)

    if args.command in ("stage", "all"):
        code = do_stage(args, checks)
        if code or args.command == "stage" or args.dry_run:
            return code
    staging = open_staging(args.staging)
    if staging is None:
        return 2
    if args.command in ("check", "all"):
        code = do_check(args, checks, staging)
        if code or args.command == "check":
            return code
    return do_move(args, checks, staging)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
