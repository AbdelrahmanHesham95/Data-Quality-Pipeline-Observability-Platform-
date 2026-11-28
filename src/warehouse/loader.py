"""Move the clean rows of checked tables into a warehouse, and keep the rejected rows apart.

The idea in three sentences. The checks you selected say which rows are bad. A row that breaks a
row-level check is REJECTED: it goes to a reject table, with the names of the checks it broke. Every
other row is CLEAN: it goes to the warehouse.

    plan_load(...)    a dry run: for every table, how many rows are clean and how many are rejected
    load_tables(...)  the real move, one table after another, then a count in the warehouse to verify it

What lands in the warehouse (names can be changed in Options):

    clean.core_account        the clean rows of core.account
    reject.core_account       the rows that broke a check, plus reject_reason and rejected_at
    dq_load.load_log          one line per table and load: when, how many rows, which checks

Only checks that look at ROWS can reject a row (not_null, unique, pattern, allowed_values, forbidden_values,
range, referential, column_compare). A check about the whole table (row_count, column_type, custom_sql)
cannot tell which rows are bad, so it is listed as "not used" and never blocks a row.
A table needs a primary key to be split, because the key is how a bad row is recognised again.

Keeping the warehouse consistent: when a parent row is rejected (say an account), the rows that refer to it
(its transactions) would be left pointing at nothing. With the option "cascade" such rows are rejected too,
with the reason "parent rejected: core.account". This follows the referential checks you selected, through
as many levels as there are.

After the move, verify_warehouse() runs the same row-level checks on the warehouse tables. A correct move
shows zero failing rows everywhere.
"""
from __future__ import annotations

import itertools
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import (Column, DateTime, Integer, MetaData, PrimaryKeyConstraint, String, Table, Text, column, func,
                        inspect, select, table)
from sqlalchemy import types as satypes
from sqlalchemy.engine import Engine
from sqlalchemy.schema import CreateSchema

from src.checks.definition import CheckDef
from src.checks.rows import primary_key
from src.checks.sqlgen import failing_rows_query, split_name
from src.results.masking import MaskPolicy

ROW_TYPES = ("not_null", "unique", "pattern", "allowed_values", "forbidden_values", "range",
             "referential", "column_compare")
MODES = {"replace": "Replace the table (rebuild it from the clean rows)",
         "add": "Add new rows only (rows already in the warehouse are skipped)"}
CHUNK = 2000
REASON_LENGTH = 500


@dataclass
class Options:
    mode: str = "replace"
    severities: tuple[str, ...] = ("error", "warning")      # checks of these severities reject rows
    max_reject_pct: float = 50.0                            # a table with more rejects than this is not moved
    copy_rejects: bool = True
    hide_sensitive: bool = False                            # replace sensitive values by fingerprints
    cascade: bool = True                                    # reject the rows whose parent row is rejected
    clean_schema: str = "clean"
    reject_schema: str = "reject"
    log_schema: str = "dq_load"

    def problems(self) -> list[str]:
        found = []
        if self.mode not in MODES:
            found.append(f"mode '{self.mode}' must be one of: {', '.join(MODES)}")
        if not 0 <= self.max_reject_pct <= 100:
            found.append("max_reject_pct must be between 0 and 100")
        for name in (self.clean_schema, self.reject_schema, self.log_schema):
            if not name or not name.replace("_", "").isalnum():
                found.append(f"schema name '{name}' must be letters, digits and _")
        if len({self.clean_schema, self.reject_schema, self.log_schema}) < 3:
            found.append("the three schema names must be different")
        return found

    def signature(self) -> tuple:
        return (self.mode, tuple(self.severities), self.max_reject_pct, self.copy_rejects, self.hide_sensitive,
                self.cascade, self.clean_schema, self.reject_schema, self.log_schema)


@dataclass
class TablePlan:
    table: str
    total: int = 0
    key_columns: list[str] = field(default_factory=list)
    used: list[str] = field(default_factory=list)                    # ids of the checks that reject rows
    used_checks: list[CheckDef] = field(default_factory=list, repr=False)
    ignored: list[tuple[str, str]] = field(default_factory=list)     # (check id, why it does not reject rows)
    rejected_keys: dict = field(default_factory=dict, repr=False)    # key -> [check ids]
    sensitive: dict[str, str] = field(default_factory=dict)          # column -> how it would be hidden
    problem: str = ""                                                # why this table will not be moved

    @property
    def rejected(self) -> int:
        return len(self.rejected_keys)

    @property
    def clean(self) -> int:
        return self.total - self.rejected

    @property
    def reject_pct(self) -> float:
        return round(100.0 * self.rejected / self.total, 2) if self.total else 0.0

    @property
    def movable(self) -> bool:
        return not self.problem


@dataclass
class TableResult:
    table: str
    target_table: str = ""
    status: str = "skipped"                  # loaded, skipped or failed
    source_rows: int = 0
    loaded_rows: int = 0                     # clean rows written in this load
    skipped_existing: int = 0                # clean rows that were already in the warehouse (add mode)
    rejected_rows: int = 0
    target_rows: int | None = None           # rows in the warehouse table afterwards
    verified: bool = False
    hidden_columns: list[str] = field(default_factory=list)
    message: str = ""


# ---- names and types ---------------------------------------------------------------------

def target_name(table: str) -> str:
    """core.account -> core_account"""
    schema, name = split_name(table)
    return f"{schema}_{name}"


def _norm(value):
    """A key value in a form that compares equal whichever way it was read (5, 5.0 and Decimal('5') are all 5)."""
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else format(value.normalize(), "f")
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).hex()
    return value


def _generic(sa_type) -> tuple[satypes.TypeEngine, bool]:
    """(a database-neutral type, True when the column must be written as text)."""
    try:
        generic = sa_type.as_generic()
    except Exception:
        return String(), True
    if isinstance(generic, (satypes.NullType, satypes.ARRAY, satypes.JSON)) or \
            type(generic).__name__ in ("NullType", "UserDefinedType"):
        return String(), True
    if getattr(generic, "collation", None):          # a SQL Server collation does not exist in PostgreSQL: the target chooses its own
        generic = generic.copy()
        generic.collation = None
    return generic, False


def read_source(engine: Engine, table: str) -> Table:
    schema, name = split_name(table)
    return Table(name, MetaData(), schema=schema, autoload_with=engine)


def build_tables(source: Table, table: str, keys: list[str], options: Options,
                 as_text: set[str]) -> tuple[Table, Table, list[str]]:
    """(the clean table, the reject table, the columns kept as text because the database-neutral type is unknown)."""
    text_columns = list(as_text)
    clean_columns, reject_columns = [], []
    for column in source.columns:
        if column.name in as_text:
            kind, converted = String(), True
        else:
            kind, converted = _generic(column.type)
        if converted and column.name in keys:
            kind = String(255)                           # SQL Server cannot index a column of unlimited length
        if converted and column.name not in text_columns:
            text_columns.append(column.name)
        # autoincrement=False: a key column is written with the value it has in the source. Without it SQL Server
        # would make the column an IDENTITY, which refuses explicit values, and PostgreSQL a SERIAL.
        clean_columns.append(Column(column.name, kind, nullable=column.nullable and column.name not in keys,
                                    autoincrement=False))
        reject_columns.append(Column(column.name, kind, nullable=True, autoincrement=False))
    clean = Table(target_name(table), MetaData(), *clean_columns,
                  *([PrimaryKeyConstraint(*keys)] if keys else []), schema=options.clean_schema)
    reject = Table(target_name(table), MetaData(), *reject_columns,
                   Column("reject_reason", String(REASON_LENGTH), nullable=False),
                   Column("rejected_at", DateTime, nullable=False), schema=options.reject_schema)
    return clean, reject, text_columns


def log_table(options: Options) -> Table:
    return Table("load_log", MetaData(),
                 Column("load_id", String(36), nullable=False), Column("loaded_at", DateTime, nullable=False),
                 Column("source", String(200)), Column("source_table", String(200)),
                 Column("target_table", String(200)), Column("mode", String(20)),
                 Column("status", String(20)), Column("source_rows", Integer), Column("loaded_rows", Integer),
                 Column("skipped_existing", Integer), Column("rejected_rows", Integer),
                 Column("checks_used", Text), Column("hidden_columns", Text), Column("message", Text),
                 schema=options.log_schema)


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ---- the dry run -------------------------------------------------------------------------

def default_tables(meta, checks: list[CheckDef]) -> list[str]:
    """The tables a person most likely wants to move: real tables that have at least one selected check,
    and the tables those checks refer to (so a warehouse holds a parent next to its children)."""
    wanted = {c.table for c in checks if c.enabled and c.table}
    wanted |= {c.params["ref_table"] for c in checks if c.enabled and c.type == "referential"}
    return sorted(t.full_name for t in meta.tables if t.kind == "table" and t.full_name in wanted)


def row_level(check: CheckDef) -> bool:
    return check.enabled and check.type in ROW_TYPES and bool(check.table)


def _count(engine: Engine, full_name: str) -> int:
    schema, name = split_name(full_name)
    with engine.connect() as conn:
        return int(conn.execute(select(func.count()).select_from(table(name, schema=schema))).scalar_one())


def plan_table(engine: Engine, table: str, checks: list[CheckDef], options: Options,
               policy: MaskPolicy | None = None) -> TablePlan:
    plan = TablePlan(table)
    try:
        plan.total = _count(engine, table)
        plan.key_columns = primary_key(engine, table)
    except Exception as exc:
        plan.problem = "the table cannot be read: " + " ".join(str(getattr(exc, "orig", exc)).split())[:150]
        return plan
    for check in (c for c in checks if c.table == table and c.enabled):
        if check.type not in ROW_TYPES:
            plan.ignored.append((check.id, "looks at the whole table, not at single rows"))
        elif check.severity not in options.severities:
            plan.ignored.append((check.id, f"severity {check.severity} does not reject rows"))
        else:
            plan.used.append(check.id)
            plan.used_checks.append(check)
    if plan.used and not plan.key_columns:
        plan.problem = "the table has no primary key, so the bad rows cannot be told apart"
        return plan
    by_id = {c.id: c for c in checks}
    width = len(plan.key_columns)
    for check_id in plan.used:
        query = failing_rows_query(by_id[check_id], key_columns=plan.key_columns, limit=None)
        try:
            with engine.connect() as conn:
                for row in conn.execute(query):
                    key = tuple(_norm(v) for v in row[:width])
                    reasons = plan.rejected_keys.setdefault(key, [])
                    if check_id not in reasons:
                        reasons.append(check_id)
        except Exception as exc:
            plan.rejected_keys = {}
            plan.problem = (f"the failing rows of check {check_id} could not be read: "
                            + " ".join(str(getattr(exc, "orig", exc)).split())[:150])
            return plan
    if policy is not None:
        try:
            columns = [c["name"] for c in inspect(engine).get_columns(*reversed(split_name(table)))]
        except Exception:
            columns = []
        for name in columns:
            mode = policy.mode_for(table, name, [])
            if mode and name not in plan.key_columns:
                plan.sensitive[name] = mode
    return plan


def _children_of(engine: Engine, plan: TablePlan, check: CheckDef, gone: set) -> dict:
    """{key: reason} of the rows of `plan.table` whose value in check.columns[0] is one of `gone`."""
    schema, name = split_name(plan.table)
    column_name = check.columns[0]
    cols = [*plan.key_columns, column_name]
    t = table(name, *[column(c) for c in cols], schema=schema)
    found = {}
    values = sorted(gone, key=str)
    for start in range(0, len(values), 500):                 # at most 500 values per query: every database accepts that
        query = select(*[t.c[c] for c in cols]).where(t.c[column_name].in_(values[start:start + 500]))
        with engine.connect() as conn:
            for row in conn.execute(query):
                found[tuple(_norm(v) for v in row[:len(plan.key_columns)])] = f"parent rejected: {check.params['ref_table']}"
    return found


def _cascade(engine: Engine, plans: list[TablePlan]) -> None:
    """Reject the rows whose parent row was rejected, again and again until nothing new is found."""
    movable = {p.table: p for p in plans if p.movable}
    for _ in range(len(plans) + 1):
        grew = False
        for plan in movable.values():
            for check in plan.used_checks:
                if check.type != "referential":
                    continue
                parent = movable.get(check.params["ref_table"])
                if (parent is None or not parent.rejected_keys or len(parent.key_columns) != 1
                        or parent.key_columns[0] != check.params["ref_column"]):
                    continue
                gone = {key[0] for key in parent.rejected_keys}
                if not all(isinstance(v, (int, str)) and not isinstance(v, bool) for v in gone):
                    note = (check.id, "rows that refer to rejected parents are not followed (the key is not a number or text)")
                    if note not in plan.ignored:
                        plan.ignored.append(note)
                    continue
                try:
                    children = _children_of(engine, plan, check, gone)
                except Exception as exc:
                    plan.problem = (f"the rows that refer to rejected rows could not be read: "
                                    + " ".join(str(getattr(exc, "orig", exc)).split())[:150])
                    plan.rejected_keys = {}
                    grew = True
                    break
                for key, reason in children.items():
                    reasons = plan.rejected_keys.setdefault(key, [])
                    if reason not in reasons:
                        reasons.append(reason)
                        grew = True
            if not plan.movable:
                movable.pop(plan.table, None)
                break
        if not grew:
            return


def plan_load(engine: Engine, checks: list[CheckDef], tables: list[str], options: Options,
              policy: MaskPolicy | None = None, progress=None) -> list[TablePlan]:
    """A dry run: nothing is written anywhere. One TablePlan per table."""
    problems = options.problems()
    if problems:
        raise ValueError("; ".join(problems))
    plans = []
    for number, table_name in enumerate(tables, start=1):
        plans.append(plan_table(engine, table_name, checks, options, policy))
        if progress:
            progress(number, len(tables), f"planned {table_name}")
    if options.cascade:
        _cascade(engine, plans)
    for plan in plans:                                       # the share of rejected rows is known only now
        if plan.movable and plan.total and plan.reject_pct > options.max_reject_pct:
            plan.problem = (f"{plan.reject_pct}% of the rows are rejected, more than the limit of "
                            f"{options.max_reject_pct}%: the table is not moved")
    return plans


def plan_rows(plans: list[TablePlan]) -> list[dict]:
    rows = []
    for p in plans:
        note = p.problem or ("hidden: " + ", ".join(p.sensitive) if p.sensitive else "ready")
        rows.append({"table": p.table, "rows": p.total, "clean": p.clean, "rejected": p.rejected,
                     "rejected %": p.reject_pct, "checks that reject": ", ".join(p.used) or "-",
                     "note": note})
    return rows


def result_rows(results: list[TableResult]) -> list[dict]:
    return [{"table": r.table, "written to": r.target_table or "-", "status": r.status,
             "rows read": r.source_rows, "clean rows written": r.loaded_rows,
             "already there": r.skipped_existing, "rejected rows": r.rejected_rows,
             "rows in warehouse": r.target_rows if r.target_rows is not None else "-",
             "verified": "yes" if r.verified else ("no" if r.status == "loaded" else "-"),
             "note": r.message} for r in results]


# ---- the real move -----------------------------------------------------------------------

def ensure_schemas(engine: Engine, names: list[str]) -> None:
    """Create the schemas that do not exist yet. (SQLite has no schemas; the tests attach them.)"""
    if engine.dialect.name == "sqlite":
        return
    existing = {s.lower() for s in inspect(engine).get_schema_names()}
    for name in names:
        if name.lower() not in existing:
            with engine.begin() as conn:
                conn.execute(CreateSchema(name))


def prepare_target(engine: Engine, options: Options) -> str:
    """Create the schemas and prove that this login may create, fill and drop a table. "" when all is well."""
    try:
        ensure_schemas(engine, [options.clean_schema, options.reject_schema, options.log_schema])
        probe = Table("write_probe", MetaData(), Column("n", Integer), schema=options.log_schema)
        with engine.begin() as conn:
            probe.drop(conn, checkfirst=True)
            probe.create(conn)
            conn.execute(probe.insert(), [{"n": 1}])
            probe.drop(conn)
        return ""
    except Exception as exc:
        raw = " ".join(str(getattr(exc, "orig", exc)).split())
        if "permission" in raw.lower() or "denied" in raw.lower():
            return "this login may not create tables in the warehouse (" + raw[:120] + ")"
        return "the warehouse cannot be prepared: " + raw[:200]


def _reason(ids: list[str]) -> str:
    text = ", ".join(ids)
    return text if len(text) <= REASON_LENGTH else text[:REASON_LENGTH - 3] + "..."


def _modes(policy: MaskPolicy | None, table: str, columns: list[str], keys: list[str], sample: list) -> dict[str, str]:
    """{column: mode} for the columns to hide. Key columns are never hidden: they identify the rows."""
    if policy is None:
        return {}
    modes = {}
    for index, name in enumerate(columns):
        if name in keys:
            continue
        mode = policy.mode_for(table, name, [row[index] for row in sample])
        if mode:
            modes[name] = mode
    return modes


def _write_log(engine: Engine, options: Options, source_label: str, plan: TablePlan, result: TableResult,
               load_id: str) -> None:
    log = log_table(options)
    with engine.begin() as conn:
        log.create(conn, checkfirst=True)
        conn.execute(log.insert(), [{
            "load_id": load_id, "loaded_at": _now(), "source": source_label[:200], "source_table": plan.table,
            "target_table": result.target_table, "mode": options.mode, "status": result.status,
            "source_rows": result.source_rows, "loaded_rows": result.loaded_rows,
            "skipped_existing": result.skipped_existing, "rejected_rows": result.rejected_rows,
            "checks_used": ", ".join(plan.used), "hidden_columns": ", ".join(result.hidden_columns),
            "message": result.message[:1000]}])


def load_table(source_engine: Engine, target: Engine, plan: TablePlan, options: Options,
               policy: MaskPolicy | None, source_label: str, load_id: str) -> TableResult:
    result = TableResult(plan.table, f"{options.clean_schema}.{target_name(plan.table)}")
    if not plan.movable:
        result.message = plan.problem
        result.rejected_rows = plan.rejected
        return result
    keys = plan.key_columns
    if options.mode == "add" and not keys:
        result.message = "'add new rows only' needs a primary key; use 'replace' for this table"
        return result
    try:
        source = read_source(source_engine, plan.table)
        names = [c.name for c in source.columns]
        key_index = [names.index(k) for k in keys]
        now = _now()
        with source_engine.connect() as sconn:
            stream = sconn.execution_options(stream_results=True).execute(select(source))
            parts = stream.partitions(CHUNK)
            first = next(parts, [])
            modes = _modes(policy, plan.table, names, keys, first)
            clean, reject, text_columns = build_tables(source, plan.table, keys, options, set(modes))
            result.hidden_columns = sorted(modes)
            converters = {i: (lambda v: None if v is None else str(v)) for i, n in enumerate(names)
                          if n in text_columns and n not in modes}
            hiders = {i: modes[n] for i, n in enumerate(names) if n in modes}

            def convert(row) -> dict:
                values = list(row)
                for i, mode in hiders.items():
                    values[i] = policy.hide(values[i], mode)
                for i, fn in converters.items():
                    values[i] = fn(values[i])
                return dict(zip(names, values))

            with target.begin() as tconn:
                if options.mode == "replace":
                    clean.drop(tconn, checkfirst=True)
                clean.create(tconn, checkfirst=True)
                present = set()
                if options.mode == "add":
                    present = {tuple(_norm(v) for v in r) for r in tconn.execute(select(*[clean.c[k] for k in keys]))}
                before = int(tconn.execute(select(func.count()).select_from(clean)).scalar_one())
                reject.drop(tconn, checkfirst=True)                  # rejects always show the latest state
                if options.copy_rejects:
                    reject.create(tconn)
                for chunk in itertools.chain([first], parts):
                    good, bad = [], []
                    for row in chunk:
                        result.source_rows += 1
                        key = tuple(_norm(row[i]) for i in key_index)
                        reasons = plan.rejected_keys.get(key)
                        if reasons:
                            bad.append({**convert(row), "reject_reason": _reason(reasons), "rejected_at": now})
                        elif key in present:
                            result.skipped_existing += 1
                        else:
                            good.append(convert(row))
                            if keys and options.mode == "add":
                                present.add(key)
                    if good:
                        tconn.execute(clean.insert(), good)
                        result.loaded_rows += len(good)
                    if bad:
                        result.rejected_rows += len(bad)
                        if options.copy_rejects:
                            tconn.execute(reject.insert(), bad)
                result.target_rows = int(tconn.execute(select(func.count()).select_from(clean)).scalar_one())
                expected = result.loaded_rows if options.mode == "replace" else before + result.loaded_rows
                result.verified = result.target_rows == expected and \
                    result.source_rows == result.loaded_rows + result.skipped_existing + result.rejected_rows
        result.status = "loaded"
        if not result.verified:
            result.message = "the row counts do not add up: check the source and the warehouse"
    except Exception as exc:
        result.status = "failed"
        result.message = " ".join(str(getattr(exc, "orig", exc)).split())[:300]
    try:
        _write_log(target, options, source_label, plan, result, load_id)
    except Exception as exc:                                         # the log is a convenience, not the data
        result.message = (result.message + " " if result.message else "") + \
            "(the load log could not be written: " + " ".join(str(getattr(exc, "orig", exc)).split())[:100] + ")"
    return result


def load_tables(source_engine: Engine, target: Engine, plans: list[TablePlan], options: Options,
                policy: MaskPolicy | None = None, source_label: str = "", progress=None) -> list[TableResult]:
    """Move the clean rows of every movable table. A failing table does not stop the others."""
    problems = options.problems()
    if problems:
        raise ValueError("; ".join(problems))
    why = prepare_target(target, options)
    if why:
        raise RuntimeError(why)
    load_id = str(uuid.uuid4())
    results = []
    for number, plan in enumerate(plans, start=1):
        results.append(load_table(source_engine, target, plan, options, policy, source_label, load_id))
        if progress:
            progress(number, len(plans), f"{plan.table}: {results[-1].status}")
    return results


# ---- proof that the warehouse is clean ---------------------------------------------------

def verify_warehouse(target: Engine, plans: list[TablePlan], results: list[TableResult],
                     options: Options) -> list[dict]:
    """Run the row-level checks that rejected rows on the warehouse tables themselves.

    A correct move gives 0 failing rows for every check. A referential check is run only when its parent
    table was moved too (otherwise the parent is not in this warehouse to compare with)."""
    from dataclasses import replace

    from src.checks.runner import run_checks

    loaded = {r.table for r in results if r.status == "loaded"}
    hidden = {r.table: set(r.hidden_columns) for r in results}
    renamed, skipped = [], []
    for plan in plans:
        if plan.table not in loaded:
            continue
        for check in plan.used_checks:
            if set(check.columns) & hidden.get(plan.table, set()):
                skipped.append({"check": check.id, "table": plan.table, "rows examined": None, "failing rows": 0,
                                "status": "skipped", "note": "a column of this check was hidden, so its values changed"})
                continue
            params = dict(check.params)
            if check.type == "referential":
                parent = check.params["ref_table"]
                if parent not in loaded:
                    continue
                params["ref_table"] = f"{options.clean_schema}.{target_name(parent)}"
            renamed.append(replace(check, table=f"{options.clean_schema}.{target_name(check.table)}", params=params))
    ran = [{"check": r.check_id, "table": r.table, "rows examined": r.total_rows,
            "failing rows": r.failed_rows, "status": r.status, "note": r.error}
           for r in run_checks(target, renamed, None, sample_limit=0)]
    return ran + skipped
