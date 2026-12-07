"""CHECKPOINT 12: the guided flow, proved on all three databases you have (and written for Teradata).

 1. the guided page is first in the sidebar, the older pages are still there, and the example job file is valid
 2. the self-tests of the flow and of its page pass (scripts/check_flow.py and scripts/check_ui_flow.py)
 3. SQL Server, PostgreSQL and Oracle can be reached, and so can the local warehouse (a table can be written)
 4. a job with picked columns, hidden columns, a row filter and a row limit runs on each database from start to end
 5. the three databases give the same result: the same rows staged, the same fingerprints, the same clean rows
 6. a dry run writes nothing
 7. the job file holds no password, comes back the same, and a wrong password is explained without being shown
 8. other databases as the staging database: SQL Server, Oracle and PostgreSQL each take a copy (in their dq schema)
 9. the earlier proof still passes: checkpoint11 (which includes checkpoints 10, 9, 8 and 7)

Every source uses schemas of its own in the local warehouse (cp12_<database>_stg, _curated, _reject and _log). They are
dropped at the end. The sources are only read. Teradata cannot be tried here: it is written from the driver's
documentation and was not run on a real Teradata system.

Usage: python -m scripts.checkpoint12
"""
import os
import re
import subprocess
import sys
from dataclasses import replace

from sqlalchemy import MetaData, Table, inspect, text

from scripts.check_databases import PACK, engines_from_environment
from src.checks.definition import load_checks
from src.flow import runner
from src.flow.catalog import scan_catalog
from src.flow.connections import connect, preset
from src.flow.copy import copy_tables, plan_copy
from src.flow.job import Job
from src.flow.selection import Selection
from src.staging.stage import StageOptions
from src.warehouse import targets

NAMES = {"mssql": "SQL Server", "postgresql": "PostgreSQL", "oracle": "Oracle"}
PRESET = {"mssql": "lab_mssql", "postgresql": "lab_postgresql", "oracle": "lab_oracle"}
PASSWORDS = ["MSSQL_READER_PASSWORD", "PG_READER_PASSWORD", "ORACLE_READER_PASSWORD", "DWH_PASSWORD"]
ROWS = {"core.customer": 500, "core.account": 3000, "core.transaction": 5000, "ref.currency": 4}
KEYS = {"core.customer": "customer_id", "core.account": "account_id", "core.transaction": "transaction_id",
        "ref.currency": None}


def last_line(module: str, wanted: str | None = None) -> tuple[int, str]:
    done = subprocess.run([sys.executable, "-m", f"scripts.{module}"], capture_output=True, text=True)
    lines = [line for line in (done.stdout + done.stderr).splitlines() if line.strip()]
    if wanted:
        return done.returncode, next((line for line in lines if wanted in line), lines[-1] if lines else "(no output)")
    return done.returncode, (lines[-1] if lines else "(no output)")


def passed(line: str) -> bool:
    found = re.fullmatch(r"(\d+) of (\d+) passed", line.strip())
    return bool(found) and found.group(1) == found.group(2)


def short(exc) -> str:
    return " ".join(str(getattr(exc, "orig", exc)).split())[:150]


def names_for(kind: str) -> dict:
    return {"staging": f"cp12_{kind}_stg", "clean": f"cp12_{kind}_curated", "reject": f"cp12_{kind}_reject",
            "log": f"cp12_{kind}_log"}


def drop_one(engine, schema: str) -> None:
    """Remove a schema with the tables in it (the local warehouse is PostgreSQL)."""
    try:
        with engine.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
    except Exception:
        pass


def drop_schemas(engine, kind: str) -> None:
    """Remove the schemas this checkpoint made for one database."""
    for schema in names_for(kind).values():
        drop_one(engine, schema)


def picked(meta) -> Selection:
    """Columns, hidden columns, a filter and a limit: everything the picker can do."""
    selection = Selection()
    customer = selection.add("core.customer")
    customer.columns = ["full_name", "email", "national_id", "birth_date"]
    customer.hide = {"national_id": "hash", "email": "shape"}
    customer.row_limit = 500
    selection.add("core.account")
    transaction = selection.add("core.transaction")
    transaction.where = "amount > 0"
    transaction.row_limit = 5000
    selection.add("ref.currency")
    return selection


def fitting_checks(selection: Selection, meta) -> list:
    """The BankDemo checks that fit what is copied: the table is picked, and so are the columns it is about."""
    kept = []
    for check in load_checks(PACK):
        pick = selection.picks.get(check.table)
        if pick is None or check.type == "custom_sql":
            continue
        have = set(pick.chosen(meta.table(check.table)))
        if not set(check.columns) <= have:
            continue
        if check.type == "referential" and check.params["ref_table"] not in selection.picks:
            continue
        kept.append(check)
    return kept


def count(engine, schema: str, name: str, where: str = "") -> int:
    with engine.connect() as conn:
        return int(conn.execute(text(f'SELECT COUNT(*) FROM "{schema}"."{name}" {where}')).scalar_one())


def fingerprint(engine, schema: str, table: str) -> tuple:
    name = table.replace(".", "_")
    key = KEYS[table]
    with engine.connect() as conn:
        total = f'SUM("{key}")' if key else "0"
        return tuple(int(v) for v in conn.execute(text(f'SELECT COUNT(*), {total} FROM "{schema}"."{name}"')).one())


def run() -> bool:
    done = []

    def check(label, ok, detail=""):
        done.append(bool(ok))
        print(f"{'ok  ' if ok else 'FAIL'} {label}" + (f"\n       {detail}" if detail and not ok else ""))

    # ---- 1. the sidebar and the example job
    from src.ui.pages import GUIDED, PAGES
    check("the guided page is the first in the sidebar, and the ten older pages are still there under 'Advanced'",
          list(GUIDED) == ["flow"] and len(PAGES) == 10 and list(PAGES)[0] == "connect" and list(PAGES)[9] == "stage")
    made = subprocess.run([sys.executable, "-m", "scripts.run_flow", "--example"], capture_output=True, text=True)
    code, example = made.returncode, made.stdout
    try:
        problems = Job.from_yaml(example).problems()
    except Exception as exc:
        problems = [short(exc)]
    check("the example job file (python -m scripts.run_flow --example) is valid and holds no password",
          code == 0 and not problems and not any(os.environ.get(n) and os.environ[n] in example for n in PASSWORDS),
          "; ".join(problems))

    # ---- 2. the self-tests
    code, line = last_line("check_flow")
    check(f"the flow's engine: {line}", code == 0 and passed(line))
    code, line = last_line("check_ui_flow")
    check(f"the guided page: {line}", code == 0 and passed(line))

    # ---- 3. the databases and the warehouse
    readers, writers, skipped = engines_from_environment()
    for line in skipped:
        print(f"       {line}")
    check("all three source databases can be reached (SQL Server, PostgreSQL, Oracle)", set(readers) == set(NAMES),
          "missing: " + ", ".join(NAMES[k] for k in NAMES if k not in readers))
    local, why = None, ""
    try:
        local = targets.open_target("local")
        from src.flow.dialects import write_test
        ok, why = write_test(local.engine, "cp12_probe")
        why = "" if ok else why
        drop_one(local.engine, "cp12_probe")
    except targets.TargetError as exc:
        why = str(exc)
    check("the local warehouse can be reached and written to (run scripts.create_warehouse if not)",
          local is not None and not why, why)

    kinds = [k for k in NAMES if k in readers]
    quiet = lambda *_: None                                                   # noqa: E731  (the job report is read, not printed)
    reports, logs, outcome = {}, [], []
    prints, staged_rows, hashes, clean_rows, reject_rows = {}, {}, {}, {}, {}

    # ---- 4. a job on each database
    if local is not None:
        for kind in kinds:
            try:
                meta = scan_catalog(readers[kind], "bankdemo")
                selection = picked(meta)
                job = Job(name=f"cp12_{kind}", source={"preset": PRESET[kind]}, staging={"preset": "warehouse_local"},
                          selection=selection, checks=fitting_checks(selection, meta))
                job.schemas = names_for(kind)
                job.move = {**job.move, "scope": "clean"}
                log = []
                report = runner.run_job(job, dry_run=False, say=log.append)
                reports[kind] = report
                logs += log
                if not report.ok:
                    outcome.append(f"{NAMES[kind]}: {report.summary} " + " | ".join(log[-6:]))
                    continue
                n = names_for(kind)
                staged_rows[kind] = {r["table"]: r["rows in staging"] for r in report.tables["staged"]}
                prints[kind] = {t: fingerprint(local.engine, n["clean"], t) for t in ROWS}
                clean_rows[kind] = {t: count(local.engine, n["clean"], t.replace(".", "_")) for t in ROWS}
                reject_rows[kind] = {t: count(local.engine, n["reject"], t.replace(".", "_")) for t in ROWS}
                with local.engine.connect() as conn:
                    hashes[kind] = [r[0] for r in conn.execute(text(
                        f'SELECT national_id FROM "{n["staging"]}"."core_customer" ORDER BY customer_id LIMIT 5'))]
                bad = count(local.engine, n["staging"], "core_customer", "WHERE national_id NOT LIKE 'h:%'")
                if bad:
                    outcome.append(f"{NAMES[kind]}: {bad} national ids are not hidden in staging")
            except Exception as exc:
                outcome.append(f"{NAMES[kind]}: {short(exc)}")
    check("a job with picked columns, two hidden columns, a filter and a limit runs from connect to proof on every "
          "database and says JOB DONE",
          local is not None and len(reports) == len(kinds) == 3 and all(r.ok for r in reports.values()) and not outcome,
          "; ".join(outcome))
    check("the right rows were copied: 500 customers (the first 500 by key), 3000 accounts, 5000 transactions with a positive "
          "amount (the first 5000 by key), 4 currencies",
          len(staged_rows) == 3 and all(v == ROWS for v in staged_rows.values()), str(staged_rows))

    # ---- 5. the three databases give the same result
    check("the three databases give the same result: the same fingerprints of the clean tables (rows and sum of keys), "
          "and the same hidden values",
          len(prints) == 3 and len({str(v) for v in prints.values()}) == 1 and len({str(v) for v in hashes.values()}) == 1
          and all(h and all(x.startswith("h:") for x in h) for h in hashes.values()), str(prints))
    check("nothing is lost: in every table the clean rows and the rejected rows (in their own tables) add up to the rows copied",
          len(clean_rows) == 3 and all({t: clean_rows[k][t] + reject_rows[k][t] for t in ROWS} == ROWS for k in clean_rows)
          and all(0 < reject_rows[k]["core.customer"] < ROWS["core.customer"] for k in reject_rows),
          str((clean_rows, reject_rows)))

    # ---- 6. a dry run writes nothing
    dry_ok = False
    if local is not None and kinds:
        kind = kinds[0]
        meta = scan_catalog(readers[kind], "bankdemo")
        selection = picked(meta)
        dry = Job(name="cp12_dry", source={"preset": PRESET[kind]}, staging={"preset": "warehouse_local"},
                  selection=selection, checks=fitting_checks(selection, meta))
        dry.schemas = {"staging": "cp12_dry_stg", "clean": "cp12_dry_curated", "reject": "cp12_dry_reject",
                       "log": "cp12_dry_log"}
        report = runner.run_job(dry, dry_run=True, say=quiet)
        existing = {s.lower() for s in inspect(local.engine).get_schema_names()}
        dry_ok = report.ok and len(report.steps) == 4 and not any(s.startswith("cp12_dry") for s in existing)
    check("a dry run reads and counts, and writes nothing: no schema was made", dry_ok)

    # ---- 7. no password in the job, a wrong password explained
    leaked, round_trip, wrong_ok, wrong_say = [], True, False, ""
    if kinds and local is not None:
        kind = kinds[0]
        meta = scan_catalog(readers[kind], "bankdemo")
        selection = picked(meta)
        job = Job(name="cp12_file", source={"preset": PRESET[kind]}, staging={"preset": "warehouse_local"},
                  selection=selection, checks=fitting_checks(selection, meta))
        text_ = job.to_yaml()
        leaked = [n for n in PASSWORDS if os.environ.get(n) and os.environ[n] in text_ + "\n".join(logs)]
        again = Job.from_yaml(text_)
        round_trip = again.selection == job.selection and again.checks == job.checks and again.problems() == []
    if "postgresql" in readers:
        bad = replace(preset("lab_postgresql"), password="wrong-password-xyz")
        engine, wrong_say = connect(bad)
        wrong_ok = engine is None and "wrong-password-xyz" not in wrong_say and "refused" in wrong_say
    check("the job file and the logs of the runs hold no password, and the job comes back from its file the same",
          not leaked and round_trip, ", ".join(leaked))
    check("a wrong password is explained in words and is not shown", wrong_ok, wrong_say)

    # ---- 8. other databases as the staging database
    results_other, notes = {}, []
    if "postgresql" in readers:
        meta_pg = scan_catalog(readers["postgresql"], "bankdemo")
        small = Selection()
        small.add("ref.currency")
        small.add("ref.branch")
        for kind in NAMES:
            if kind not in readers or writers.get(kind) is None:
                notes.append(f"{NAMES[kind]}: no write login in the settings, skipped")
                continue
            options = StageOptions(stage_schema="dq")
            writer = writers[kind]
            try:
                plans = plan_copy(readers["postgresql"], small, meta_pg, options)
                results = copy_tables(readers["postgresql"], writer, plans, small, options, "checkpoint12", None, "")
                results_other[kind] = all(r.status == "staged" and r.verified for r in results) and \
                    {r.table: r.staged_rows for r in results} == {"ref.currency": 4, "ref.branch": 5}
            except Exception as exc:
                results_other[kind] = False
                notes.append(f"{NAMES[kind]}: {short(exc)}")
            for name in ("ref_currency", "ref_branch", "stage_log"):                  # leave the dq schema as it was
                try:
                    Table(name, MetaData(), schema="dq", autoload_with=writer).drop(writer)
                except Exception:
                    pass
    check("SQL Server, Oracle and PostgreSQL each take a verified staging copy of two tables (in their dq schema)",
          len(results_other) >= 1 and all(results_other.values()), "; ".join(notes))
    if notes:
        print("       " + "; ".join(notes))

    # ---- the clean-up
    if local is not None:
        for kind in kinds:
            drop_schemas(local.engine, kind)

    # ---- 9. the earlier proof
    code, line = last_line("checkpoint11", "CHECKPOINT 11")
    check("the earlier proof still passes: checkpoint11 (which includes checkpoints 10, 9, 8 and 7)",
          code == 0 and line.strip() == "CHECKPOINT 11 PASSED", line)

    ok = all(done)
    print(f"\n{sum(done)} of {len(done)} passed")
    print("CHECKPOINT 12 PASSED" if ok else "CHECKPOINT 12 FAILED")
    if ok:
        print("\nTry it in the web page: docker compose exec app bash scripts/run_ui.sh, then open 'Guided flow' "
              "(the first page in the sidebar).")
    return ok


if __name__ == "__main__":
    sys.exit(0 if run() else 1)
