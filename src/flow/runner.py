"""Run a job from start to end: connect, scan, copy to staging, check, transform and move, prove.

This is the whole guided flow without the page, so it can run from the command line (scripts/run_flow.py) and from a
scheduler. Every step says what it did in plain words; a step that fails stops the steps after it, except that one
table failing to copy or move does not stop the other tables (the report then says the job was not fully done).

    run_job(job, env, dry_run=False, say=print, connections=None)  ->  JobReport

With dry_run=True nothing is written anywhere: the source is read (scanned and counted) and the report says what
would be copied. `connections` lets a caller that already holds the logins (the page) skip reading passwords from env.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field

from sqlalchemy.engine import Engine

from src.flow.catalog import scan_catalog
from src.flow.connections import Connection, connect
from src.flow.copy import copy_tables, plan_copy
from src.flow.dialects import KIND_LABEL, SchemaError, ensure_schema, explain, kind_of, write_test
from src.flow.job import SAME, Job, resolve
from src.results.masking import default_policy
from src.staging.mover import move_plan_rows, move_result_rows, move_tables, plan_move, verify_move
from src.flow.check_forms import run_flow_checks
from src.flow.fixes import fix_and_recheck
from src.flow.same_db import is_same_database, same_database_problems
from src.staging.stage import stage_plan_rows, stage_result_rows, staged_tables


@dataclass
class Step:
    name: str
    ok: bool = True
    lines: list[str] = field(default_factory=list)


@dataclass
class JobReport:
    steps: list[Step] = field(default_factory=list)
    ok: bool = True
    tables: dict = field(default_factory=dict)            # the lists of rows the page shows: plan, staged, checks, move, proof

    @property
    def summary(self) -> str:
        done = [s for s in self.steps if s.ok]
        bad = [s.name for s in self.steps if not s.ok]
        return ("JOB DONE: every step passed." if self.ok and not bad else
                f"JOB NOT DONE: {len(done)} steps passed, problem in: {', '.join(bad) or 'a table'}.")


def _open(label: str, spec, env: dict, given: dict | None) -> tuple[Connection | None, Engine | None, str]:
    try:
        connection = (given or {}).get(label) or resolve(spec, env)
    except ValueError as exc:
        return None, None, f"{label}: {exc}"
    engine, why = connect(connection)
    if engine is None:
        return connection, None, f"{label} ({connection.label}): {why}"
    return connection, engine, ""


def run_job(job: Job, env: dict | None = None, dry_run: bool = False, say=print,
            connections: dict | None = None) -> JobReport:
    env = dict(os.environ) if env is None else env
    report = JobReport()

    def step(name: str) -> Step:
        s = Step(name)
        report.steps.append(s)
        say(f"== {name}")
        return s

    def stop(s: Step, message: str) -> JobReport:
        s.ok, report.ok = False, False
        s.lines.append(message)
        say("   " + message)
        return report

    def note(s: Step, message: str) -> None:
        s.lines.append(message)
        say("   " + message)

    s = step("1. The job file")
    problems = job.problems()
    if problems:
        return stop(s, "the job has problems: " + "; ".join(problems))
    note(s, f"job {job.name}: {len(job.selection.picks)} tables, {len(job.checks)} checks, "
            f"scope {job.move.get('scope', 'clean')}")

    s = step("2. Connect")
    source_conn, source, why = _open("source", job.source, env, connections)
    if source is None:
        return stop(s, why)
    note(s, f"source: {source_conn.label}" + (f"  ({source_conn.note})" if source_conn.note else ""))
    staging_conn, staging, why = _open("staging", job.staging, env, connections)
    if staging is None:
        return stop(s, why)
    note(s, f"staging: {staging_conn.label}")
    if job.warehouse == SAME:
        warehouse_conn, warehouse = staging_conn, staging
        note(s, "warehouse: the same database as staging")
    else:
        warehouse_conn, warehouse, why = _open("warehouse", job.warehouse, env, connections)
        if warehouse is None:
            return stop(s, why)
        note(s, f"warehouse: {warehouse_conn.label}" + (f"  ({warehouse_conn.note})" if warehouse_conn.note else ""))

    s = step("3. Scan the source")
    try:
        meta = scan_catalog(source, source_conn.database or source_conn.host)
    except Exception as exc:
        return stop(s, "the scan failed: " + explain(exc, kind_of(source), source_conn.password))
    wrong = job.selection.problems(meta)
    if wrong:
        return stop(s, "the selection does not fit the source: " + "; ".join(wrong))
    note(s, f"found {len(meta.tables)} tables; {len(job.selection.picks)} are selected")

    s = step("4. Copy to staging")
    options = job.stage_options()
    if is_same_database(source_conn, staging_conn):
        wrong, careful = same_database_problems(source_conn, staging_conn, options.stage_schema, meta)
        if wrong:
            return stop(s, wrong[0])
        for why in careful:
            note(s, "careful: " + why)
        note(s, f"staging is the source's own database, in the new schema {options.stage_schema}")
    try:
        plans = plan_copy(source, job.selection, meta, options)
    except Exception as exc:
        return stop(s, str(exc))
    report.tables["copy plan"] = stage_plan_rows(plans)
    for p in plans:
        note(s, f"{p.table}: {p.rows} rows, {len(p.columns)} columns" + (f"  PROBLEM: {p.problem}" if p.problem else ""))
    if any(p.problem for p in plans):
        s.ok, report.ok = False, False
    if dry_run:
        note(s, "dry run: nothing was written")
        return report
    ok, why = write_test(staging, options.stage_schema, staging_conn.user)
    if not ok:
        return stop(s, "staging cannot be written: " + why)
    try:
        policy = default_policy() if any(p.hide for p in job.selection.picks.values()) else None
        results = copy_tables(source, staging, plans, job.selection, options, source_conn.label, policy,
                              staging_conn.user)
    except Exception as exc:
        return stop(s, str(exc))
    report.tables["staged"] = stage_result_rows(results)
    for r in results:
        note(s, f"{r.table}: {r.status}, {r.staged_rows if r.staged_rows is not None else '-'} rows"
                + (f"  ({r.message})" if r.message else ""))
    if any(r.status != "staged" or not r.verified for r in results):
        s.ok, report.ok = False, False
    wanted = set(job.selection.picks)
    staged = {k: v for k, v in staged_tables(staging, options).items() if k in wanted}
    if not staged:
        return stop(s, "no table could be copied")

    s = step("5. Check the staging copy")
    checks = [c for c in job.checks if c.table in staged or not c.table]
    first = run_flow_checks(staging, checks, staged)
    results_, left_out, _ = first
    fixes = [f for f in job.fixes if f.check in {c.id for c in checks}]
    if fixes and any(r.status == "fail" for r in results_):
        before = sum(r.status == "fail" for r in results_)
        try:
            results_, left_out, _, fix_rows = fix_and_recheck(staging, checks, staged, first, fixes,
                                                              job.selection.narrow(meta))
        except Exception as exc:
            return stop(s, "the fixes could not be made: " + str(exc)[:300])
        report.tables["fixes"] = fix_rows
        note(s, f"{before} checks found problems; {len(fix_rows)} fixes were tried on the staging copy and the checks ran again")
        for row in fix_rows:
            note(s, f"fix for {row['check']}: {row['fix']}: {row['status']}, {row['rows changed']} rows changed"
                    + (f"  ({row['note']})" if row["note"] else ""))
        if any(row["status"] == "failed" for row in fix_rows):
            s.ok, report.ok = False, False
    failing = [r for r in results_ if r.status == "fail"]
    report.tables["checks"] = [{"check": r.check_id, "table": r.table, "status": r.status,
                                "failed rows": r.failed_rows, "failed %": r.failed_pct} for r in results_]
    note(s, f"{len(results_)} checks ran: {len(results_) - len(failing)} passed, {len(failing)} found problems")
    for check_id, reason in left_out:
        note(s, f"left out {check_id}: {reason}")

    s = step("6. Prepare the warehouse")
    move_options = job.move_options()
    schemas = [move_options.clean_schema, move_options.reject_schema, move_options.log_schema]
    try:
        for schema in schemas:
            ensure_schema(warehouse, schema, warehouse_conn.user)
    except SchemaError as exc:
        return stop(s, str(exc))
    ok, why = write_test(warehouse, move_options.log_schema, warehouse_conn.user)
    if not ok:
        return stop(s, "the warehouse cannot be written: " + why)
    note(s, f"{KIND_LABEL.get(kind_of(warehouse), kind_of(warehouse))} warehouse ready: schemas {', '.join(schemas)}")

    s = step("7. Move")
    try:
        move = plan_move(staging, checks, staged, move_options)
    except Exception as exc:
        return stop(s, str(exc))
    report.tables["move plan"] = move_plan_rows(move)
    for row in report.tables["move plan"]:
        note(s, f"{row['table']}: {row['clean']} clean, {row['rejected']} rejected ({row['note']})")
    moved, made = move_tables(staging, warehouse, move, move_options, job.transforms, source_conn.label)
    report.tables["moved"] = move_result_rows(moved)
    for r in moved:
        note(s, f"{r.table}: {r.status}, {r.loaded_rows} rows written, {r.rejected_rows} rejected"
                + (f"  ({r.message})" if r.message else ""))
    if any(r.status != "loaded" or not r.verified for r in moved):
        s.ok, report.ok = False, False

    s = step("8. Prove it")
    proof = verify_move(warehouse, move, moved, move_options, made)
    report.tables["proof"] = proof
    bad = [p for p in proof if p["status"] not in ("pass", "skipped")]
    note(s, f"{len(proof)} proofs: {sum(p['status'] == 'pass' for p in proof)} passed, "
            f"{sum(p['status'] == 'skipped' for p in proof)} skipped, {len(bad)} failed")
    if bad:
        s.ok, report.ok = False, False
    say(report.summary)
    return report
