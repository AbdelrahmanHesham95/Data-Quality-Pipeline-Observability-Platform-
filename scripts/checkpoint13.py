"""CHECKPOINT 13: the guided flow with every kind of check, fixes, and staging in the source's own database.

 1. the self-tests of Phase 13 pass: the checks form (13.1), the fixes (13.2), the same database (13.3), the schema
    rule (13.4), and the self-tests of the flow and of its page
 2. SQL Server, PostgreSQL and Oracle can be reached, and so can the local warehouse
 3. on each database a job with fixes runs from start to end (JOB DONE): the fixes change exactly the rows the answer key
    says are bad, the checks pass on the second run, and more clean rows reach the warehouse than without the fixes
 4. the three databases give the same result for it
 5. staging in the source's own database (a second login, a new stg_ schema, the warehouse schemas next to it) runs on
    every database that lets the lab write login create a schema; it needs at least one
 6. a scan of the source ignores the staging schema, and the Phase 7 comparison of the three databases still agrees
    while the staging schema exists
 7. the job file holds no password
 8. the earlier proof still passes: checkpoint12 (which includes checkpoints 11, 10, 9, 8 and 7)

The sources are only read; the second login writes only into schemas called stg_cp13_<database> and cp13_<database>_...,
which are dropped at the end. Teradata cannot be tried here: it is written from the driver's documentation and was not
run on a real Teradata system.

Usage: python -m scripts.checkpoint13
"""
import os
import subprocess
import sys

from sqlalchemy import text

from scripts.check_databases import engines_from_environment
from scripts.checkpoint12 import (NAMES, PASSWORDS, PRESET, drop_one, fitting_checks, last_line, passed, short)
from src.flow import runner
from src.flow.catalog import scan_catalog
from src.flow.job import Job
from src.flow.selection import Selection
from src.flow.fixes import FixChoice
from src.warehouse import targets

#  check id -> the fix that is chosen for it. These three are range checks; "clamp" pulls a value back to its limit.
FIXES = [FixChoice("negative_balance", "clamp"), FixChoice("negative_amount", "clamp"),
         FixChoice("future_birth_date", "clamp")]
TABLES = ["core.customer", "core.account", "core.transaction", "ref.currency"]


def everything() -> Selection:
    """All rows and all columns of the four tables: the fixes act on the planted defects, so none may be filtered out."""
    selection = Selection()
    for name in TABLES:
        selection.add(name)
    return selection


def names_for(kind: str, same: bool = False) -> dict:
    base = f"cp13_{kind}"
    return {"staging": f"stg_{base}" if same else f"{base}_stg", "clean": f"{base}_curated",
            "reject": f"{base}_reject", "log": f"{base}_log"}


def local_schemas(engine, kind: str) -> None:
    for schema in names_for(kind).values():
        drop_one(engine, schema)


def drop_in_source(engine, kind_name: str, schema: str) -> str:
    """Remove a schema that the second login made inside a source database. "" when it is gone, else a sentence."""
    try:
        with engine.begin() as conn:
            if kind_name == "oracle":
                conn.execute(text(f"DROP USER {schema} CASCADE"))
            elif kind_name == "mssql":
                for (name,) in conn.execute(text(
                        "SELECT t.name FROM sys.tables t JOIN sys.schemas s ON s.schema_id = t.schema_id "
                        "WHERE s.name = :s"), {"s": schema}).all():
                    conn.execute(text(f"DROP TABLE [{schema}].[{name}]"))
                conn.execute(text(f"DROP SCHEMA [{schema}]"))
            else:
                conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        return ""
    except Exception as exc:
        return f"{schema} was left behind ({short(exc)}); remove it by hand"


def answer_key(engine) -> dict:
    with engine.connect() as conn:
        return {n: int(c) for n, c in conn.execute(text("SELECT check_name, expected_count FROM lab.answer_key")).all()}


def run() -> bool:
    done = []

    def check(label, ok, detail=""):
        done.append(bool(ok))
        print(f"{'ok  ' if ok else 'FAIL'} {label}" + (f"\n       {detail}" if detail and not ok else ""))

    # ---- 1. the self-tests
    for module, label in (("check_checks13", "13.1 the checks form and your own SQL"), ("check_fixes13", "13.2 the fixes"),
                          ("check_samedb13", "13.3 staging in the same database"),
                          ("check_final13", "13.4 the staging schema is not part of the source"),
                          ("check_staged13", "13.4 the staging copy is scanned with the second login"),
                          ("check_flow", "the flow's engine"), ("check_ui_flow", "the guided page")):
        code, line = last_line(module)
        check(f"{label}: {line}", code == 0 and passed(line))

    # ---- 2. the databases and the warehouse
    readers, writers, skipped = engines_from_environment()
    for line in skipped:
        print(f"       {line}")
    check("all three source databases can be reached (SQL Server, PostgreSQL, Oracle)", set(readers) == set(NAMES),
          "missing: " + ", ".join(NAMES[k] for k in NAMES if k not in readers))
    local, why = None, ""
    try:
        local = targets.open_target("local")
        from src.flow.dialects import write_test
        ok, why = write_test(local.engine, "cp13_probe")
        why = "" if ok else why
        drop_one(local.engine, "cp13_probe")
    except targets.TargetError as exc:
        why = str(exc)
    check("the local warehouse can be reached and written to (run scripts.create_warehouse if not)",
          local is not None and not why, why)

    kinds = [k for k in NAMES if k in readers]
    plain, fixed, problems, wrong_rows = {}, {}, [], []
    keys = {}

    # ---- 3. a job with fixes on each database
    if local is not None:
        for kind in kinds:
            try:
                keys[kind] = answer_key(readers[kind])
                meta = scan_catalog(readers[kind], "bankdemo")
                selection = everything()
                checks = fitting_checks(selection, meta)
                names = names_for(kind)
                for label, choices in (("plain", []), ("fixed", FIXES)):
                    local_schemas(local.engine, kind)
                    job = Job(name=f"cp13_{kind}_{label}", source={"preset": PRESET[kind]},
                              staging={"preset": "warehouse_local"}, selection=selection, checks=checks)
                    job.schemas = dict(names)
                    job.move = {**job.move, "scope": "clean"}
                    job.fixes = list(choices)
                    log = []
                    report = runner.run_job(job, dry_run=False, say=log.append)
                    if not report.ok or len(report.steps) != 8:
                        problems.append(f"{NAMES[kind]} ({label}): {report.summary} " + " | ".join(log[-6:]))
                        break
                    (plain if label == "plain" else fixed)[kind] = report
                    if label == "fixed":
                        for row in report.tables["fixes"]:
                            want = keys[kind][row["check"]]
                            if row["status"] != "fixed" or row["rows changed"] != want:
                                wrong_rows.append(f"{NAMES[kind]} {row['check']}: {row['status']}, "
                                                  f"{row['rows changed']} rows changed, the answer key says {want}")
            except Exception as exc:
                problems.append(f"{NAMES[kind]}: {short(exc)}")
            finally:
                local_schemas(local.engine, kind)
    check("a job with fixes runs on every database from connect to proof and says JOB DONE (eight steps, three fixes)",
          local is not None and len(fixed) == len(plain) == len(kinds) == 3 and not problems
          and all(len(r.tables.get("fixes", [])) == 3 for r in fixed.values()), "; ".join(problems))
    check("each fix changed exactly the rows the answer key lists as bad (negative balance, negative amount, future birth date)",
          len(fixed) == 3 and not wrong_rows, "; ".join(wrong_rows))

    def still_failing(report):
        return {c["check"]: c["status"] for c in report.tables["checks"]}

    check("after the fixes the three checks pass on the second run, and the others still find their planted defects",
          len(fixed) == 3 and all(
              all(still_failing(r)[f.check] == "pass" for f in FIXES) and
              any(s == "fail" for c, s in still_failing(r).items() if c not in {f.check for f in FIXES})
              for r in fixed.values()), str({k: still_failing(r) for k, r in fixed.items()})[:400])

    def moved_clean(report):
        return sum(r["clean"] for r in report.tables["move plan"])

    def rejected(report):
        return sum(r["rejected rows"] for r in report.tables["moved"])

    check("with the fixes more clean rows reach the warehouse, and fewer rows are rejected, than without them",
          len(fixed) == 3 and all(moved_clean(fixed[k]) > moved_clean(plain[k]) and rejected(fixed[k]) < rejected(plain[k])
                                  for k in fixed),
          str({k: (moved_clean(plain[k]), moved_clean(fixed[k])) for k in fixed}))

    # ---- 4. the same result everywhere
    check("the three databases give the same result: the same fixes, the same rows moved, the same rows rejected",
          len(fixed) == 3 and len({str([(r["check"], r["rows changed"]) for r in v.tables["fixes"]]) for v in fixed.values()}) == 1
          and len({moved_clean(v) for v in fixed.values()}) == 1 and len({rejected(v) for v in fixed.values()}) == 1,
          str({k: (moved_clean(v), rejected(v)) for k, v in fixed.items()}))

    # ---- 5. staging in the source's own database
    same_ok, same_notes, left_behind, jobs_text = {}, [], [], []
    before = {kind: {t.full_name for t in scan_catalog(readers[kind], "bankdemo").tables} for kind in kinds}
    for kind in kinds:
        if writers.get(kind) is None:
            same_notes.append(f"{NAMES[kind]}: no write login in the settings, skipped")
            continue
        names = names_for(kind, same=True)
        meta = scan_catalog(readers[kind], "bankdemo")
        selection = everything()
        job = Job(name=f"cp13_{kind}_same", source={"preset": PRESET[kind]},
                  staging={"preset": PRESET[kind], "writer": True}, selection=selection,
                  checks=fitting_checks(selection, meta))
        job.schemas = dict(names)
        job.fixes = list(FIXES)
        job.move = {**job.move, "scope": "clean"}
        jobs_text.append(job.to_yaml())
        log = []
        try:
            report = runner.run_job(job, dry_run=False, say=log.append)
        except Exception as exc:
            report = None
            same_notes.append(f"{NAMES[kind]}: {short(exc)}")
        if report is not None and report.ok:
            same_ok[kind] = report
        elif report is not None:
            same_notes.append(f"{NAMES[kind]}: {report.summary} " + " | ".join(log[-4:]))
    check("staging in the source's own database (a second login, a new stg_ schema) runs from start to end on at least one "
          "database, and on every database whose lab write login may create a schema",
          len(same_ok) >= 1 and all(r.ok and len(r.steps) == 8 and any("own database" in line for s in r.steps for line in s.lines)
                                    for r in same_ok.values()), "; ".join(same_notes))
    for note in same_notes:
        print(f"       {note}")

    # ---- 6. the scan ignores the staging schema; the comparison still agrees
    seen = {}
    for kind in same_ok:
        # The job's warehouse schemas (curated, reject, log) are real tables of this database, and a login that may read
        # them sees them. Only the staging schema must stay out of a scan.
        own = {name for key, name in names_for(kind, same=True).items() if key != "staging"}
        seen[kind] = {t.full_name for t in scan_catalog(readers[kind], "bankdemo").tables if t.schema not in own}
    check("a scan of the source finds the same tables as before the copy: the staging schema inside it is not listed",
          bool(same_ok) and all(seen[k] == before[k] for k in seen), str({k: sorted(seen[k] ^ before[k]) for k in seen}))
    ignore = ",".join(n for k in same_ok for key, n in names_for(k, same=True).items() if key != "staging")
    compared = subprocess.run([sys.executable, "-m", "scripts.check_databases"], capture_output=True, text=True,
                              env={**os.environ, "DQ_IGNORE_SCHEMAS": ignore})
    agree = compared.returncode == 0 and "ALL DATABASES AGREE" in compared.stdout
    check("the Phase 7 comparison of the three databases still agrees while the staging schema exists", agree,
          (compared.stdout.strip().splitlines() or ["(no output)"])[-3:].__repr__())

    # ---- 7. no password in a job file
    leaked = [n for n in PASSWORDS if os.environ.get(n) and any(os.environ[n] in text_ for text_ in jobs_text)]
    check("the job files hold no password, and name both logins of a same-database job without one",
          bool(jobs_text) and not leaked and all("writer: true" in t.lower() for t in jobs_text), ", ".join(leaked))

    # ---- the clean-up
    for kind in same_ok:
        names = names_for(kind, same=True)
        for schema in (names["clean"], names["reject"], names["log"], names["staging"]):
            left = drop_in_source(writers[kind], kind, schema)
            if left:
                left_behind.append(left)
    if left_behind:
        print("       " + "; ".join(left_behind))
    if local is not None:
        for kind in kinds:
            local_schemas(local.engine, kind)

    # ---- 8. the earlier proof
    code, line = last_line("checkpoint12", "CHECKPOINT 12")
    check("the earlier proof still passes: checkpoint12 (which includes checkpoints 11, 10, 9, 8 and 7)",
          code == 0 and line.strip() == "CHECKPOINT 12 PASSED", line)

    ok = all(done)
    print(f"\n{sum(done)} of {len(done)} passed")
    print("CHECKPOINT 13 PASSED" if ok else "CHECKPOINT 13 FAILED")
    if ok:
        print("\nTry it in the web page: docker compose exec app bash scripts/run_ui.sh, then open 'Guided flow'.")
    return ok


if __name__ == "__main__":
    sys.exit(0 if run() else 1)
