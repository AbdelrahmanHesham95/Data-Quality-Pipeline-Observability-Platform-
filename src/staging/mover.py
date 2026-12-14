"""Move the data from staging to a target database, after the checks: only the clean rows, or all rows, with
transformations if you wish.

The idea in four sentences. The checks have been run on the staging copy (stage.py), and they say which rows
are bad. You choose the SCOPE: "clean" moves only the rows that passed every row-level check and keeps the others
in reject tables (as in Phase 9), "all" moves every row and writes the names of the checks a row broke in a column
called dq_reject_reason (empty for a clean row), so the next system can decide. Transformations (transform.py)
are applied to the rows that move, after the checks, so the checks always judge the data as it really was. The
staging copy is only read: it stays as it is, so you can move again with another scope or other transformations.

    plan_move(...)    a dry run: for every table, how many rows are clean and how many are rejected
    move_tables(...)  the real move, one table after another, then a count in the target to verify it
    verify_move(...)  the proof: the checks (or the flagged rows) are looked at again in the target

What lands in the target (the schema names can be changed in MoveOptions):

    clean.core_account        the rows that moved (all rows when the scope is "all", plus dq_reject_reason)
    reject.core_account       scope "clean" only: the rows that broke a check, as they were in staging
    dq_load.load_log          one line per table and move
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field, replace

from sqlalchemy import Column, DateTime, MetaData, PrimaryKeyConstraint, String, Table, column, func, select, table
from sqlalchemy.engine import Engine

from src.checks.definition import CheckDef
from src.staging.stage import staged_checks
from src.staging.transform import NAME, Prepared, TableTransform, now_utc, prepare
from src.warehouse.loader import (CHUNK, REASON_LENGTH, Options, TablePlan, TableResult, _generic, _norm, _now,
                                  _reason, _write_log, plan_load, prepare_target, read_source, target_name)

SCOPES = {"clean": "Only the clean rows (the rows that broke a check go to reject tables)",
          "all": "All rows (a row that broke a check is marked in the column dq_reject_reason)"}
FLAG = "dq_reject_reason"


class _Invalid(Exception):
    """A transformation that does not fit the table: the table is not written, the others carry on."""


@dataclass
class MoveOptions(Options):
    """The options of Phase 9 (which checks reject a row, the safety limit, the schema names), plus the scope."""
    scope: str = "clean"
    table_names: dict = field(default_factory=dict)       # source table -> its name in the warehouse (default: core_account)

    def problems(self) -> list[str]:
        found = super().problems()
        if self.scope not in SCOPES:
            found.append(f"scope '{self.scope}' must be one of: {', '.join(SCOPES)}")
        for source, new in sorted(self.table_names.items()):
            if not NAME.match(str(new)):
                found.append(f"the name '{new}' for {source} must start with a letter or _ and use only letters, digits and _")
        used: dict[str, str] = {}
        for source in sorted(self.table_names):
            other = used.setdefault(str(self.table_names[source]).lower(), source)
            if other != source:
                found.append(f"{source} and {other} would both be called {self.table_names[source]}")
        return found

    def signature(self) -> tuple:
        return super().signature() + (self.scope, tuple(sorted((k, str(v)) for k, v in self.table_names.items())))


def moved_name(options: MoveOptions, source_table: str) -> str:
    """The name a table has in the warehouse: the one chosen in the options, else the usual one (core.account -> core_account)."""
    return str(options.table_names.get(source_table) or target_name(source_table))


@dataclass
class MovePlan:
    plans: list[TablePlan] = field(default_factory=list)             # one per staged table (staging names)
    original: dict = field(default_factory=dict)                     # staging table -> source table
    left_out: list[tuple[str, str]] = field(default_factory=list)    # (check id, why it is not used)


def _clean_reason(reasons: list[str], original: dict) -> str:
    text_ = _reason(reasons)
    for staged, source in original.items():
        text_ = text_.replace(staged, source)                         # "parent rejected: stg.core_account" -> core.account
    return text_


# ---- the dry run -------------------------------------------------------------------------

def plan_move(staging: Engine, checks: list[CheckDef], staged: dict[str, str], options: MoveOptions,
              progress=None) -> MovePlan:
    """Nothing is written. Which staged rows are clean and which are rejected, by the checks on the staging copy."""
    problems = options.problems()
    if problems:
        raise ValueError("; ".join(problems))
    rewritten, left_out = staged_checks(checks, staged)
    plans = plan_load(staging, rewritten, list(staged.values()), options, None, progress)
    return MovePlan(plans, {v: k for k, v in staged.items()}, left_out)


def move_plan_rows(move: MovePlan) -> list[dict]:
    rows = []
    for p in move.plans:
        rows.append({"table": move.original[p.table], "rows": p.total, "clean": p.clean, "rejected": p.rejected,
                     "rejected %": p.reject_pct, "checks that reject": ", ".join(p.used) or "-",
                     "note": p.problem or "ready"})
    return rows


def move_result_rows(results: list[TableResult]) -> list[dict]:
    return [{"table": r.table, "written to": r.target_table or "-", "status": r.status, "rows read": r.source_rows,
             "rows written": r.loaded_rows, "rejected rows": r.rejected_rows,
             "rows in target": r.target_rows if r.target_rows is not None else "-",
             "verified": "yes" if r.verified else ("no" if r.status == "loaded" else "-"), "note": r.message}
            for r in results]


# ---- the real move -----------------------------------------------------------------------

def _kinds(source: Table) -> list[tuple[str, object, bool]]:
    """[(column, database-neutral type, written as text)] for the columns of a staging table."""
    found = []
    for col in source.columns:
        kind, converted = _generic(col.type)
        found.append((col.name, kind, converted))
    return found


def _tables(source: Table, prepared: Prepared, plan: TablePlan, options: MoveOptions, original: str):
    """(the table of moved rows, the reject table or None)."""
    schema, name = options.clean_schema, moved_name(options, original)
    columns = list(prepared.out_columns)
    if options.scope == "all":
        columns.append(Column(FLAG, String(REASON_LENGTH), nullable=True))
    keys = prepared.key_names
    moved = Table(name, MetaData(), *columns, *([PrimaryKeyConstraint(*keys)] if keys else []), schema=schema)
    reject = None
    if options.scope == "clean":
        raw = [Column(c.name, _generic(c.type)[0], nullable=True, autoincrement=False) for c in source.columns]
        reject = Table(name, MetaData(), *raw, Column("reject_reason", String(REASON_LENGTH), nullable=False),
                       Column("rejected_at", DateTime, nullable=False), schema=options.reject_schema)
    return moved, reject


def move_table(staging: Engine, target: Engine, plan: TablePlan, options: MoveOptions, original: dict,
               transform: TableTransform | None, label: str, load_id: str) -> tuple[TableResult, Prepared | None]:
    source_table = original[plan.table]
    result = TableResult(source_table, f"{options.clean_schema}.{moved_name(options, source_table)}")
    if not plan.movable:
        result.message = plan.problem
        result.rejected_rows = plan.rejected
        return result, None
    prepared = None
    try:
        source = read_source(staging, plan.table)
        names = [c.name for c in source.columns]
        kinds = _kinds(source)
        prepared = prepare(transform, [(n, k) for n, k, _ in kinds], plan.key_columns, source_table)
        if prepared.problems:
            raise _Invalid("the transformation is not valid: " + "; ".join(prepared.problems))
        text_columns = {n for n, _, converted in kinds if converted}
        convert = [i for i, n in enumerate(names) if n in text_columns]
        key_index = [names.index(k) for k in plan.key_columns]
        moved, reject = _tables(source, prepared, plan, options, source_table)
        now, stamp = _now(), now_utc()
        with target.begin() as tconn:
            moved.drop(tconn, checkfirst=True)
            moved.create(tconn)
            if options.scope == "clean":
                reject.drop(tconn, checkfirst=True)               # rejects always show the latest state
                if options.copy_rejects:
                    reject.create(tconn)
            with staging.connect() as sconn:
                stream = sconn.execution_options(stream_results=True).execute(select(source))
                for chunk in stream.partitions(CHUNK):
                    good, bad = [], []
                    for row in chunk:
                        result.source_rows += 1
                        values = list(row)
                        for i in convert:
                            values[i] = None if values[i] is None else str(values[i])
                        reasons = plan.rejected_keys.get(tuple(_norm(row[i]) for i in key_index))
                        if reasons and options.scope == "clean":
                            bad.append({**dict(zip(names, values)), "reject_reason": _clean_reason(reasons, original),
                                        "rejected_at": now})
                            continue
                        out = prepared.apply(values, stamp)
                        if options.scope == "all":
                            out[FLAG] = _clean_reason(reasons, original) if reasons else None
                            result.rejected_rows += 1 if reasons else 0
                        good.append(out)
                    if good:
                        tconn.execute(moved.insert(), good)
                        result.loaded_rows += len(good)
                    if bad:
                        result.rejected_rows += len(bad)
                        if options.copy_rejects:
                            tconn.execute(reject.insert(), bad)
            result.target_rows = int(tconn.execute(select(func.count()).select_from(moved)).scalar_one())
            result.verified = result.target_rows == result.loaded_rows and (
                result.source_rows == result.loaded_rows + (result.rejected_rows if options.scope == "clean" else 0))
        result.status = "loaded"
        if not result.verified:
            result.message = "the row counts do not add up: check staging and the target"
    except _Invalid as exc:                                          # nothing was written for this table
        result.status = "failed"
        result.message = str(exc)[:600]
    except Exception as exc:
        result.status = "failed"
        result.message = " ".join(str(getattr(exc, "orig", exc)).split())[:300]
    try:
        _write_log(target, options, f"{label} (scope: {options.scope})", plan, result, load_id)
    except Exception as exc:                                         # the log is a convenience, not the data
        result.message = (result.message + " " if result.message else "") + \
            "(the load log could not be written: " + " ".join(str(getattr(exc, "orig", exc)).split())[:100] + ")"
    return result, prepared


def move_tables(staging: Engine, target: Engine, move: MovePlan, options: MoveOptions,
                transforms: dict[str, TableTransform] | None = None, label: str = "staging", progress=None):
    """Move every movable table. A failing table does not stop the others. Returns (results, {source table: Prepared})."""
    problems = options.problems()
    if problems:
        raise ValueError("; ".join(problems))
    transforms = transforms or {}
    unknown = [t for t in transforms if t not in move.original.values()]
    why = prepare_target(target, options)
    if why:
        raise RuntimeError(why)
    load_id, results, made = str(uuid.uuid4()), [], {}
    for number, plan in enumerate(move.plans, start=1):
        source_table = move.original[plan.table]
        result, prepared = move_table(staging, target, plan, options, move.original, transforms.get(source_table),
                                      label, load_id)
        results.append(result)
        if prepared is not None:
            made[source_table] = prepared
        if progress:
            progress(number, len(move.plans), f"{source_table}: {result.status}")
    for name in unknown:                                             # a transformation for a table that was not staged
        results.append(TableResult(name, status="skipped",
                                   message="a transformation is written for this table, but it is not staged"))
    return results, made


# ---- the proof ---------------------------------------------------------------------------

def verify_move(target: Engine, move: MovePlan, results: list[TableResult], options: MoveOptions,
                made: dict[str, Prepared]) -> list[dict]:
    """Look again at what was written.

    Scope "clean": the row-level checks that rejected rows are run on the target tables and must find 0 failing
    rows. A check is left out when one of its columns was changed or dropped by a transformation (its values are
    no longer the ones the check judged). Scope "all": the target must hold every row, and exactly the rows that
    broke a check must be marked."""
    from src.checks.runner import run_checks

    loaded = {r.table for r in results if r.status == "loaded"}
    by_source = {move.original[p.table]: p for p in move.plans}
    report, rewritten = [], []
    if options.scope == "all":
        for source_table in sorted(loaded):
            plan = by_source[source_table]
            t = table(moved_name(options, source_table), column(FLAG), schema=options.clean_schema)
            with target.connect() as conn:
                rows = int(conn.execute(select(func.count()).select_from(t)).scalar_one())
                flagged = int(conn.execute(select(func.count()).select_from(t).where(t.c[FLAG].is_not(None))).scalar_one())
            ok = rows == plan.total and flagged == plan.rejected
            report.append({"check": "all rows moved, bad rows marked", "table": source_table, "rows examined": rows,
                           "failing rows": 0 if ok else abs(flagged - plan.rejected) + abs(rows - plan.total),
                           "status": "pass" if ok else "fail",
                           "note": f"{flagged} rows marked, {plan.rejected} expected"})
        return report
    skipped = []
    for plan in move.plans:
        source_table = move.original[plan.table]
        if source_table not in loaded:
            continue
        prepared = made[source_table]
        for check in plan.used_checks:
            columns = {c for c in check.columns}
            if check.type == "referential":
                parent_table = move.original[check.params["ref_table"]]
                parent = made.get(parent_table)
                if parent_table not in loaded or parent is None:
                    continue
                if check.params["ref_column"] in parent.touched or check.params["ref_column"] not in parent.out_names:
                    skipped.append({"check": check.id, "table": source_table, "rows examined": None,
                                    "failing rows": 0, "status": "skipped",
                                    "note": "the column of the parent table was changed or dropped"})
                    continue
            if columns & prepared.touched or not columns <= set(prepared.out_names):
                skipped.append({"check": check.id, "table": source_table, "rows examined": None, "failing rows": 0,
                                "status": "skipped", "note": "a column of this check was changed or dropped"})
                continue
            params = dict(check.params)
            if check.type == "referential":
                parent_table = move.original[check.params["ref_table"]]
                params["ref_table"] = f"{options.clean_schema}.{moved_name(options, parent_table)}"
                params["ref_column"] = made[parent_table].out_names[check.params["ref_column"]]
            rewritten.append(replace(check, table=f"{options.clean_schema}.{moved_name(options, source_table)}",
                                     columns=[prepared.out_names[c] for c in check.columns], params=params))
    ran = [{"check": r.check_id, "table": r.table, "rows examined": r.total_rows, "failing rows": r.failed_rows,
            "status": r.status, "note": r.error} for r in run_checks(target, rewritten, None, sample_limit=0)]
    return ran + skipped
