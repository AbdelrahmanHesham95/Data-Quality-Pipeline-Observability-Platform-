"""Staging: copy the source tables, exactly as they are, into a schema of a database you may write to.

The idea in four sentences. Staging is the first stop of the data: every row of every chosen table is copied,
good or bad, nothing is rejected and nothing is changed. The checks are then run on the staging copy, so the
source database is read once and never asked to do the heavy work again. After the checks, the data moves on
(see mover.py): only the clean rows, or all rows, with transformations if you wish. Staging is a copy, so it can
be thrown away and made again at any time.

    plan_stage(...)    a dry run: for every table, how many rows and which key
    stage_tables(...)  the real copy, one table after another, then a count in staging to verify it
    staged_checks(...) the same checks, rewritten to point at the staging tables
    staged_tables(...) what is staged right now (read from the staging log)

What lands in the staging database (the schema name can be changed in StageOptions):

    stg.core_account       the rows of core.account, as they were in the source
    stg.stage_log          one line per table and copy: when, how many rows, from where
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field, replace

from sqlalchemy import (Column, DateTime, Integer, MetaData, PrimaryKeyConstraint, String, Table, Text, func,
                        inspect, select)
from sqlalchemy.engine import Engine

from src.checks.definition import CheckDef
from src.checks.rows import primary_key
from src.checks.sqlgen import split_name
from src.warehouse.loader import CHUNK, _count, _generic, _now, ensure_schemas, read_source, target_name


@dataclass
class StageOptions:
    stage_schema: str = "stg"

    def problems(self) -> list[str]:
        name = self.stage_schema
        if not name or not name.replace("_", "").isalnum():
            return [f"schema name '{name}' must be letters, digits and _"]
        return []

    def signature(self) -> tuple:
        return (self.stage_schema,)


@dataclass
class StagePlan:
    table: str                                                   # the source table, for example core.account
    staged_as: str = ""                                          # the staging table, for example stg.core_account
    rows: int = 0
    columns: list[str] = field(default_factory=list)
    key_columns: list[str] = field(default_factory=list)
    problem: str = ""                                            # why this table will not be staged

    @property
    def stageable(self) -> bool:
        return not self.problem


@dataclass
class StageResult:
    table: str
    staged_as: str = ""
    status: str = "skipped"                                      # staged, skipped or failed
    source_rows: int = 0
    staged_rows: int | None = None
    verified: bool = False
    message: str = ""


def stage_name(table: str, options: StageOptions) -> str:
    """core.account -> stg.core_account"""
    return f"{options.stage_schema}.{target_name(table)}"


def log_table(options: StageOptions) -> Table:
    return Table("stage_log", MetaData(),
                 Column("stage_id", String(36), nullable=False), Column("staged_at", DateTime, nullable=False),
                 Column("source", String(200)), Column("source_table", String(200)),
                 Column("staging_table", String(200)), Column("status", String(20)),
                 Column("source_rows", Integer), Column("staged_rows", Integer), Column("message", Text),
                 schema=options.stage_schema)


def _short(exc) -> str:
    return " ".join(str(getattr(exc, "orig", exc)).split())[:200]


# ---- the dry run -------------------------------------------------------------------------

def plan_stage(source: Engine, tables: list[str], options: StageOptions, progress=None) -> list[StagePlan]:
    """Nothing is written. One StagePlan per table: its rows, its columns and its primary key."""
    problems = options.problems()
    if problems:
        raise ValueError("; ".join(problems))
    plans = []
    for number, name in enumerate(tables, start=1):
        plan = StagePlan(name, stage_name(name, options))
        try:
            plan.rows = _count(source, name)
            plan.columns = [c.name for c in read_source(source, name).columns]
            plan.key_columns = primary_key(source, name)
        except Exception as exc:
            plan.problem = "the table cannot be read: " + _short(exc)[:150]
        plans.append(plan)
        if progress:
            progress(number, len(tables), f"planned {name}")
    return plans


def stage_plan_rows(plans: list[StagePlan]) -> list[dict]:
    return [{"table": p.table, "will be staged as": p.staged_as, "rows": p.rows,
             "primary key": ", ".join(p.key_columns) or "none",
             "note": p.problem or ("ready" if p.key_columns else "ready (no primary key: rows cannot be told apart later)")}
            for p in plans]


def stage_result_rows(results: list[StageResult]) -> list[dict]:
    return [{"table": r.table, "staged as": r.staged_as or "-", "status": r.status, "rows read": r.source_rows,
             "rows in staging": r.staged_rows if r.staged_rows is not None else "-",
             "verified": "yes" if r.verified else ("no" if r.status == "staged" else "-"), "note": r.message}
            for r in results]


# ---- the copy ----------------------------------------------------------------------------

def build_stage_table(source: Table, plan: StagePlan, options: StageOptions) -> tuple[Table, set[str]]:
    """(the staging table, the columns written as text because their database-neutral type is unknown).

    The staging table has the columns of the source table, with the same keys and the same NOT NULL rules: it
    is a copy, and the rows came from a table that already obeyed them."""
    keys, text_columns, columns = plan.key_columns, set(), []
    for column in source.columns:
        kind, converted = _generic(column.type)
        if converted:
            text_columns.add(column.name)
            if column.name in keys:
                kind = String(255)                    # SQL Server cannot index a column of unlimited length
        # autoincrement=False: a key is written with the value it has in the source (no IDENTITY, no SERIAL)
        columns.append(Column(column.name, kind, nullable=column.nullable and column.name not in keys,
                              autoincrement=False))
    schema, name = split_name(plan.staged_as)
    table = Table(name, MetaData(), *columns, *([PrimaryKeyConstraint(*keys)] if keys else []), schema=schema)
    return table, text_columns


def prepare_stage(engine: Engine, options: StageOptions) -> str:
    """Create the schema and prove that this login may create, fill and drop a table. "" when all is well."""
    try:
        ensure_schemas(engine, [options.stage_schema])
        probe = Table("write_probe", MetaData(), Column("n", Integer), schema=options.stage_schema)
        with engine.begin() as conn:
            probe.drop(conn, checkfirst=True)
            probe.create(conn)
            conn.execute(probe.insert(), [{"n": 1}])
            probe.drop(conn)
        return ""
    except Exception as exc:
        raw = _short(exc)
        if "permission" in raw.lower() or "denied" in raw.lower():
            return "this login may not create tables in the staging database (" + raw[:120] + ")"
        return "the staging database cannot be prepared: " + raw


def stage_table(source: Engine, staging: Engine, plan: StagePlan, options: StageOptions) -> StageResult:
    result = StageResult(plan.table, plan.staged_as)
    if not plan.stageable:
        result.message = plan.problem
        return result
    try:
        src = read_source(source, plan.table)
        names = [c.name for c in src.columns]
        stage, text_columns = build_stage_table(src, plan, options)
        convert = [i for i, n in enumerate(names) if n in text_columns]
        with source.connect() as sconn:
            stream = sconn.execution_options(stream_results=True).execute(select(src))
            with staging.begin() as tconn:
                stage.drop(tconn, checkfirst=True)
                stage.create(tconn)
                for chunk in stream.partitions(CHUNK):
                    batch = []
                    for row in chunk:
                        values = list(row)
                        for i in convert:
                            values[i] = None if values[i] is None else str(values[i])
                        batch.append(dict(zip(names, values)))
                    result.source_rows += len(batch)
                    tconn.execute(stage.insert(), batch)
                result.staged_rows = int(tconn.execute(select(func.count()).select_from(stage)).scalar_one())
        result.status = "staged"
        result.verified = result.staged_rows == result.source_rows
        if not result.verified:
            result.message = "the row counts do not add up: check the source and the staging database"
        elif result.source_rows != plan.rows:
            result.message = f"the table changed while it was copied ({plan.rows} rows at the preview, {result.source_rows} now)"
    except Exception as exc:
        result.status = "failed"
        result.message = _short(exc)[:300]
    return result


def _write_log(staging: Engine, options: StageOptions, label: str, result: StageResult, stage_id: str) -> None:
    log = log_table(options)
    with staging.begin() as conn:
        log.create(conn, checkfirst=True)
        conn.execute(log.insert(), [{
            "stage_id": stage_id, "staged_at": _now(), "source": label[:200], "source_table": result.table,
            "staging_table": result.staged_as, "status": result.status, "source_rows": result.source_rows,
            "staged_rows": result.staged_rows, "message": result.message[:1000]}])


def stage_tables(source: Engine, staging: Engine, plans: list[StagePlan], options: StageOptions,
                 source_label: str = "", progress=None) -> list[StageResult]:
    """Copy every stageable table. A failing table does not stop the others. The source is only read."""
    problems = options.problems()
    if problems:
        raise ValueError("; ".join(problems))
    why = prepare_stage(staging, options)
    if why:
        raise RuntimeError(why)
    stage_id = str(uuid.uuid4())
    results = []
    for number, plan in enumerate(plans, start=1):
        result = stage_table(source, staging, plan, options)
        results.append(result)
        try:
            _write_log(staging, options, source_label, result, stage_id)
        except Exception as exc:                      # the log is a convenience, not the data
            result.message = (result.message + " " if result.message else "") + \
                "(the staging log could not be written: " + _short(exc)[:100] + ")"
        if progress:
            progress(number, len(plans), f"{plan.table}: {result.status}")
    return results


# ---- what is staged ----------------------------------------------------------------------

def staged_tables(staging: Engine, options: StageOptions) -> dict[str, str]:
    """{source table: staging table} for the tables that are staged now, newest copy first.

    Read from the staging log, and only the tables that still exist in the staging schema are listed."""
    try:
        present = {n.lower() for n in inspect(staging).get_table_names(schema=options.stage_schema)}
        log = log_table(options)
        if log.name.lower() not in present:
            return {}
        with staging.connect() as conn:
            rows = conn.execute(select(log.c.source_table, log.c.staging_table, log.c.status)
                                .order_by(log.c.staged_at.desc())).all()
    except Exception:
        return {}
    newest: dict[str, tuple[str, str]] = {}
    for source_table, staging_table, status in rows:
        newest.setdefault(source_table, (staging_table, status))      # the first line seen is the newest
    return {name: staged for name, (staged, status) in newest.items()
            if status == "staged" and staged and split_name(staged)[1].lower() in present}


def staged_checks(checks: list[CheckDef], staged: dict[str, str]) -> tuple[list[CheckDef], list[tuple[str, str]]]:
    """(the checks rewritten to point at the staging tables, [(check id, why a check was left out)]).

    A check is rewritten when its table is staged. A referential check also needs its parent table in staging.
    A custom SQL check names its own tables, so it cannot be rewritten."""
    used, left_out = [], []
    for check in checks:
        if not check.enabled:
            continue
        if check.type == "custom_sql":
            left_out.append((check.id, "custom SQL names its own tables, so it cannot be pointed at staging"))
            continue
        if check.table not in staged:
            left_out.append((check.id, f"{check.table} is not staged"))
            continue
        params = dict(check.params)
        if check.type == "referential":
            parent = check.params["ref_table"]
            if parent not in staged:
                left_out.append((check.id, f"the parent table {parent} is not staged"))
                continue
            params["ref_table"] = staged[parent]
        used.append(replace(check, table=staged[check.table], params=params))
    return used, left_out


def run_staging_checks(staging: Engine, checks: list[CheckDef], staged: dict[str, str], progress=None):
    """Run the checks on the staging copy. Returns (results, [(check id, why left out)], the checks that were run).

    The results carry the staging names of the tables; each result's check_id is the id of the original check."""
    from src.checks.runner import run_checks

    rewritten, left_out = staged_checks(checks, staged)
    meta = None
    if any(c.type == "column_type" for c in rewritten):
        from src.inspector.scan import scan
        schemas = tuple(sorted({t.split(".")[0] for t in staged.values() if "." in t}))
        meta = scan(staging, "staging", keep_schemas=schemas, only_schemas=schemas)
    return run_checks(staging, rewritten, meta, progress=progress), left_out, rewritten
