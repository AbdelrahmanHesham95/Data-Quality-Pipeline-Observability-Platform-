"""CHECKPOINT 9: moving clean rows into a warehouse, proved on all three source databases.

 1. SQL Server, PostgreSQL and Oracle can be reached, and so can the local warehouse (a table can be written)
 2. the loader passes its self-test (scripts/check_warehouse.py) and the page passes its own (scripts/check_ui_warehouse.py)
 3. the dry run gives the same numbers on every source: 2000 customers (85 rejected), 3000 accounts (24),
    20000 transactions (467), 800 loans (46)
 4. every source is moved into the local warehouse, every table verified, and the same checks run on the
    warehouse find 0 failing rows
 5. the three warehouses hold the same clean rows (same count and same sum of keys, table by table)
 6. loading again with 'add new rows only' writes nothing and says so
 7. Azure SQL Database, when it is set up in .env: the same move, then the same proof (otherwise it is skipped)
 8. the earlier proof still passes: checkpoint8

The moves use schemas of their own (cp9_<database>_clean, _reject and _log). They are dropped at the end,
so the warehouse is left as it was.

Usage: python -m scripts.checkpoint9
"""
import re
import subprocess
import sys

from sqlalchemy import inspect, text

from scripts.check_databases import PACK, engines_from_environment
from src.checks.definition import load_checks
from src.warehouse import targets
from src.warehouse.loader import (Options, default_tables, load_tables, plan_load, prepare_target, verify_warehouse)

NAMES = {"mssql": "SQL Server", "postgresql": "PostgreSQL", "oracle": "Oracle"}
NUMERIC_KEYS = {"core.customer", "core.account", "core.transaction", "core.loan"}
EXPECTED = {"core.customer": (2000, 85), "core.account": (3000, 24), "core.transaction": (20000, 467),
            "core.loan": (800, 46), "ref.currency": (4, 0)}


def last_line(module: str, wanted: str | None = None) -> tuple[int, str]:
    done = subprocess.run([sys.executable, "-m", f"scripts.{module}"], capture_output=True, text=True)
    lines = [l for l in (done.stdout + done.stderr).splitlines() if l.strip()]
    if wanted:
        return done.returncode, next((l for l in lines if wanted in l), lines[-1] if lines else "(no output)")
    return done.returncode, (lines[-1] if lines else "(no output)")


def passed(line: str, count: int | None = None) -> bool:
    found = re.fullmatch(r"(\d+) of (\d+) passed", line.strip())
    return bool(found) and found.group(1) == found.group(2) and (count is None or int(found.group(1)) == count)


class Lab:                                           # the tables of the pack, in the shape default_tables reads
    @staticmethod
    def names(checks):
        return type("M", (), {"tables": [type("T", (), {"full_name": n, "kind": "table"}) for n in sorted(
            {c.table for c in checks if c.table} | {c.params["ref_table"] for c in checks if c.type == "referential"})]})


def options_for(kind: str) -> Options:
    return Options(clean_schema=f"cp9_{kind}_clean", reject_schema=f"cp9_{kind}_reject", log_schema=f"cp9_{kind}_log")


def drop_schemas(engine, options: Options) -> None:
    """Remove the schemas this checkpoint made, with the tables in them."""
    for schema in (options.clean_schema, options.reject_schema, options.log_schema):
        try:
            if engine.dialect.name == "postgresql":
                with engine.begin() as conn:
                    conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
            elif schema in {s for s in inspect(engine).get_schema_names()}:
                for table in inspect(engine).get_table_names(schema=schema):
                    with engine.begin() as conn:
                        conn.execute(text(f"DROP TABLE [{schema}].[{table}]"))
                with engine.begin() as conn:
                    conn.execute(text(f"DROP SCHEMA [{schema}]"))
        except Exception:
            pass


def fingerprint(engine, options: Options, plans) -> dict:
    """{table: (rows, sum of the first key column)} of the clean tables in a warehouse (a text key gives sum 0)."""
    found = {}
    for plan in plans:
        if plan.key_columns and plan.movable:
            name = f"{options.clean_schema}.{plan.table.replace('.', '_')}"
            total = f"SUM({plan.key_columns[0]})" if plan.table in NUMERIC_KEYS else "0"
            with engine.connect() as conn:
                found[plan.table] = tuple(int(v) for v in conn.execute(text(f"SELECT COUNT(*), {total} FROM {name}")).one())
    return found


def run() -> bool:
    done = []

    def check(label, ok, detail=""):
        done.append(bool(ok))
        print(f"{'ok  ' if ok else 'FAIL'} {label}" + (f"\n       {detail}" if detail and not ok else ""))

    checks = load_checks(PACK)
    tables = default_tables(Lab.names(checks), checks)

    # ---- 1. the databases and the warehouse
    readers, writers, skipped = engines_from_environment()
    for line in skipped:
        print(f"       {line}")
    check("all three source databases can be reached (SQL Server, PostgreSQL, Oracle)", set(readers) == set(NAMES),
          "missing: " + ", ".join(NAMES[k] for k in NAMES if k not in readers))
    local, why = None, ""
    try:
        local = targets.open_target("local")
        why = prepare_target(local.engine, Options(log_schema="cp9_probe_log"))
        drop_schemas(local.engine, Options(clean_schema="cp9_probe_clean", reject_schema="cp9_probe_reject",
                                           log_schema="cp9_probe_log"))
    except targets.TargetError as exc:
        why = str(exc)
    check("the local warehouse can be reached and written to (run scripts.create_warehouse if not)",
          local is not None and not why, why)

    # ---- 2. the self-tests
    code, line = last_line("check_warehouse")
    check(f"the loader: {line}", code == 0 and passed(line, 53))
    code, line = last_line("check_ui_warehouse")
    check(f"the warehouse page: {line}", code == 0 and passed(line, 28))

    # ---- 3. the dry run on every source
    plans, problems = {}, []
    for kind, reader in readers.items():
        try:
            plans[kind] = plan_load(reader, checks, tables, options_for(kind))
            got = {p.table: (p.total, p.rejected) for p in plans[kind]}
            if got != EXPECTED:
                problems.append(f"{NAMES[kind]}: {got}")
        except Exception as exc:
            problems.append(f"{NAMES[kind]}: {' '.join(str(getattr(exc, 'orig', exc)).split())[:150]}")
    check("the dry run gives the same numbers on every source: 2000/85 customers, 3000/24 accounts, 20000/467 "
          "transactions, 800/46 loans, 4/0 currencies (rows / rejected)",
          len(plans) == len(readers) == 3 and not problems, "; ".join(problems))

    # ---- 4 and 5. move every source into the local warehouse
    options, prints, outcome = {}, {}, []
    if local is not None:
        for kind, reader in readers.items():
            if kind not in plans:
                continue
            options[kind] = options_for(kind)
            try:
                results = load_tables(reader, local.engine, plans[kind], options[kind], None, f"{kind}:checkpoint9")
                proof = verify_warehouse(local.engine, plans[kind], results, options[kind])
                bad = [r.table for r in results if r.status != "loaded" or not r.verified]
                wrong = [p["check"] for p in proof if p["failing rows"] or p["status"] != "pass"]
                outcome.append("" if not bad and not wrong and len(proof) == 15 else
                               f"{NAMES[kind]}: not loaded or not verified {bad}; failing on the warehouse {wrong}; {len(proof)} proofs")
                prints[kind] = fingerprint(local.engine, options[kind], plans[kind])
            except Exception as exc:
                outcome.append(f"{NAMES[kind]}: {' '.join(str(getattr(exc, 'orig', exc)).split())[:150]}")
    check("every source is moved into the local warehouse, every table verified, and the same 15 row-level "
          "checks find 0 failing rows on the warehouse",
          local is not None and len(prints) == len(readers) == 3 and not any(outcome), "; ".join(o for o in outcome if o))
    kinds = list(prints)
    want = {"core.customer": 1915, "core.account": 2976, "core.transaction": 19533, "core.loan": 754}
    check("the three warehouses hold the same clean rows: the same count and the same sum of keys in every table "
          "(1915 customers, 2976 accounts, 19533 transactions, 754 loans)",
          len(kinds) == 3 and all(prints[k] == prints[kinds[0]] for k in kinds[1:])
          and {t: prints[kinds[0]][t][0] for t in want} == want, str(prints))

    # ---- 6. 'add' writes nothing the second time
    again = []
    if local is not None and "postgresql" in readers and "postgresql" in options:
        add = Options(mode="add", clean_schema=options["postgresql"].clean_schema,
                      reject_schema=options["postgresql"].reject_schema, log_schema=options["postgresql"].log_schema)
        replanned = plan_load(readers["postgresql"], checks, tables, add)
        results = load_tables(readers["postgresql"], local.engine, replanned, add, None, "postgresql:checkpoint9")
        again = [r for r in results if r.loaded_rows or not r.verified or r.status != "loaded"]
    check("loading again with 'add new rows only' writes nothing and every table still verifies",
          bool(local is not None and "postgresql" in options) and not again, str(again))

    # ---- 7. Azure SQL Database, if it is set up
    if targets.missing_settings("azure"):
        print("skip Azure SQL Database: not set up in .env (that is fine; see the Azure step of the course)")
    else:
        azure_ok, detail = False, ""
        try:
            azure = targets.open_target("azure")
            kind = next(iter(readers))
            az_options = options_for("azure")
            try:
                plan = plan_load(readers[kind], checks, tables, az_options)
                results = load_tables(readers[kind], azure.engine, plan, az_options, None, f"{kind}:checkpoint9")
                proof = verify_warehouse(azure.engine, plan, results, az_options)
                azure_ok = (all(r.status == "loaded" and r.verified for r in results)
                            and not any(p["failing rows"] or p["status"] != "pass" for p in proof))
                detail = str([(r.table, r.status, r.message) for r in results if r.status != "loaded" or not r.verified])
            finally:
                drop_schemas(azure.engine, az_options)
        except Exception as exc:
            detail = targets.explain(exc)
        check("Azure SQL Database: the same move, every table verified, 0 failing rows on the warehouse", azure_ok, detail)

    # ---- the clean-up
    if local is not None:
        for opt in options.values():
            drop_schemas(local.engine, opt)

    # ---- 8. the earlier proof
    code, line = last_line("checkpoint8", "CHECKPOINT 8")
    check("the earlier proof still passes: checkpoint8 (which includes checkpoint7)", code == 0 and line.strip() == "CHECKPOINT 8 PASSED", line)

    ok = all(done)
    print(f"\n{sum(done)} of {len(done)} passed")
    print("CHECKPOINT 9 PASSED" if ok else "CHECKPOINT 9 FAILED")
    if ok:
        print("\nMove the data from the web page: docker compose exec app bash scripts/run_ui.sh, then open 8. Warehouse.")
    return ok


if __name__ == "__main__":
    sys.exit(0 if run() else 1)
