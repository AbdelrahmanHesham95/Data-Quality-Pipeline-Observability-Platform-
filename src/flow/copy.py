"""The staging copy of the guided flow: copy only what was picked, into any of the four databases.

It does what src/staging/stage.py does (an exact copy, nothing rejected, nothing changed, a count to verify it, a
log line per table), and three things more:

    columns    only the picked columns are copied (the primary key columns always are)
    rows       a filter (where) and a limit (the first N rows, in key order) can narrow what is copied
    hiding     a sensitive column can be copied with its values hidden (a fingerprint, a shape, or [REDACTED])

The staging copy is the first stop of the data, so a hidden column stays hidden from then on: the checks, the
transformations and the final tables all read the staging copy, never the source again.

    plan_copy(...)     a dry run: for every table the rows, the columns, the key
    copy_tables(...)   the real copy; afterwards staged_tables() (src/staging/stage.py) lists what is there
"""
from __future__ import annotations

import uuid

from sqlalchemy import (Column, MetaData, PrimaryKeyConstraint, String, Table, func, select, text)
from sqlalchemy.engine import Engine

from src.flow.dialects import explain, kind_of, write_test
from src.flow.selection import Selection, TablePick
from src.inspector.model import DatabaseMeta
from src.results.masking import MaskPolicy
from src.staging.stage import StagePlan, StageOptions, StageResult, _short, _write_log, stage_name
from src.checks.sqlgen import split_name
from src.warehouse.loader import CHUNK, _generic, read_source

HIDDEN_LENGTH = 1000                     # a hidden column is written as text of this length


def _selectable(src: Table, pick: TablePick, names: list[str], keys: list[str]):
    """The query that reads the picked columns, rows and order from the source table."""
    query = select(*[src.c[n] for n in names])
    if pick.where.strip():
        query = query.where(text(pick.where.strip()))
    if pick.row_limit:
        order = [src.c[k] for k in keys] or [src.c[names[0]]]
        query = query.order_by(*order).limit(pick.row_limit)
    return query


# ---- the dry run ----------------------------------------------------------------------------------------

def plan_copy(source: Engine, selection: Selection, meta: DatabaseMeta, options: StageOptions,
              progress=None) -> list[StagePlan]:
    """Nothing is written. One StagePlan per picked table: its rows (after the filter and the limit), columns, key."""
    problems = options.problems() + selection.problems(meta)
    if problems:
        raise ValueError("; ".join(problems))
    plans = []
    for number, (name, pick) in enumerate(selection.picks.items(), start=1):
        plan = StagePlan(name, stage_name(name, options))
        table = meta.table(name)
        plan.columns = pick.chosen(table)
        plan.key_columns = [k for k in table.primary_key if k in plan.columns]
        try:
            src = read_source(source, name)
            missing = [n for n in plan.columns if n not in src.c]
            if missing:
                raise ValueError("these columns are not in the source any more: " + ", ".join(missing))
            query = _selectable(src, pick, plan.columns, plan.key_columns)
            with source.connect() as conn:
                plan.rows = int(conn.execute(select(func.count()).select_from(query.subquery())).scalar_one())
        except Exception as exc:
            plan.problem = "the table cannot be read: " + _short(exc)[:150]
        plans.append(plan)
        if progress:
            progress(number, len(selection.picks), f"planned {name}")
    return plans


# ---- the copy -------------------------------------------------------------------------------------------

def build_copy_table(src: Table, plan: StagePlan, pick: TablePick) -> tuple[Table, set[str]]:
    """(the staging table, the columns written as text). Same keys and NOT NULL rules as the source."""
    keys, text_columns, columns = plan.key_columns, set(), []
    for name in plan.columns:
        column = src.c[name]
        if name in pick.hide:
            kind, converted = String(HIDDEN_LENGTH), False
        else:
            kind, converted = _generic(column.type)
            if converted:
                text_columns.add(name)
                if name in keys:
                    kind = String(255)                   # a key column of unlimited length cannot be indexed
        nullable = column.nullable and name not in keys
        columns.append(Column(name, kind, nullable=nullable, autoincrement=False))
    schema, name = split_name(plan.staged_as)
    table = Table(name, MetaData(), *columns, *([PrimaryKeyConstraint(*keys)] if keys else []), schema=schema)
    return table, text_columns


def prepare_copy(staging: Engine, options: StageOptions, login: str = "") -> str:
    """Create the staging schema and prove that this login may create, fill and drop a table. "" when all is well."""
    ok, why = write_test(staging, options.stage_schema, login)
    return "" if ok else why


def copy_table(source: Engine, staging: Engine, plan: StagePlan, pick: TablePick, options: StageOptions,
               policy: MaskPolicy | None = None) -> StageResult:
    result = StageResult(plan.table, plan.staged_as)
    if not plan.stageable:
        result.message = plan.problem
        return result
    try:
        if pick.hide and policy is None:
            raise ValueError("some columns are to be hidden, but no hiding policy was given")
        src = read_source(source, plan.table)
        stage, text_columns = build_copy_table(src, plan, pick)
        names = plan.columns
        convert = [i for i, n in enumerate(names) if n in text_columns]
        hide = {i: pick.hide[n] for i, n in enumerate(names) if n in pick.hide}
        with source.connect() as sconn:
            stream = sconn.execution_options(stream_results=True).execute(
                _selectable(src, pick, names, plan.key_columns))
            with staging.begin() as tconn:
                stage.drop(tconn, checkfirst=True)
                stage.create(tconn)
                for chunk in stream.partitions(CHUNK):
                    batch = []
                    for row in chunk:
                        values = list(row)
                        for i, mode in hide.items():
                            values[i] = policy.hide(values[i], mode)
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
        if pick.hide and result.verified and not result.message:
            result.message = "hidden: " + ", ".join(sorted(pick.hide))
    except Exception as exc:
        result.status = "failed"
        result.message = explain(exc, kind_of(staging))[:300]
    return result


def copy_tables(source: Engine, staging: Engine, plans: list[StagePlan], selection: Selection,
                options: StageOptions, source_label: str = "", policy: MaskPolicy | None = None,
                login: str = "", progress=None) -> list[StageResult]:
    """Copy every table that can be copied. A failing table does not stop the others. The source is only read."""
    problems = options.problems()
    if problems:
        raise ValueError("; ".join(problems))
    why = prepare_copy(staging, options, login)
    if why:
        raise RuntimeError(why)
    stage_id = str(uuid.uuid4())
    results = []
    for number, plan in enumerate(plans, start=1):
        result = copy_table(source, staging, plan, selection.picks[plan.table], options, policy)
        results.append(result)
        try:
            _write_log(staging, options, source_label, result, stage_id)
        except Exception as exc:                          # the log is a convenience, not the data
            result.message = (result.message + " " if result.message else "") + \
                "(the staging log could not be written: " + _short(exc)[:100] + ")"
        if progress:
            progress(number, len(plans), f"{plan.table}: {result.status}")
    return results
