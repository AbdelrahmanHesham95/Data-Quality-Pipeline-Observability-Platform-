"""Suggest fixes for failing checks, as SQL scripts that a person reviews and runs.

The tool never changes the checked database. For every check that failed it offers a few ways to fix
the rows, each one as a SQL statement written for the database in use (SQL Server, PostgreSQL, Oracle):

    not_null          fill the empty values with a value you choose, or delete the rows
    unique            keep the first row of each group and clear (or delete) the other rows
    pattern           clear the values that do not fit the pattern, or delete the rows
    allowed_values    set the wrong values to one allowed value, clear them, or delete the rows
    forbidden_values  clear the forbidden values, or delete the rows
    range             move the value to the nearest limit, flip a negative sign, clear it, or delete the rows
    referential       clear the value that has no parent, or delete the rows
    column_compare    swap the two values, or delete the rows
    row_count, column_type, custom_sql   no statement: these look at the table, not at single rows

Every suggestion also offers "review the rows by hand". A fix script is written so that it changes nothing
until you decide: it shows a preview of the rows, runs the change inside a transaction and ends with
ROLLBACK. You change that last word to COMMIT only after you have looked at the row count.

The statements aim at exactly the rows that the check reports as failing. They are built from the same
query that finds the failing rows (src/checks/sqlgen.py), so "the rows to fix" and "the rows the check
counts" can never drift apart.

Nothing in this file connects to a database. It only writes text.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation

from sqlalchemy import and_, case, column, delete, exists, func, literal, null, select, table, update
from sqlalchemy.dialects import mssql, oracle, postgresql, sqlite
from sqlalchemy.engine import Engine

from src.checks.definition import CheckDef
from src.checks.rows import primary_key
from src.checks.runner import CheckResult
from src.checks.sqlgen import _bound, failing_rows_query, split_name
from src.inspector.model import DatabaseMeta

DIALECTS = {"mssql": mssql.dialect, "postgresql": postgresql.dialect, "oracle": oracle.dialect,
            "sqlite": sqlite.dialect}

ROW_TYPES = ("not_null", "unique", "pattern", "allowed_values", "forbidden_values", "range",
             "referential", "column_compare")
NUMBER_TYPES = ("integer", "decimal")
DATE_TYPES = ("date", "timestamp")
PREVIEW_ROWS = 20

# How each database starts, ends and counts a transaction.
WRAPPERS = {
    "mssql": {"begin": "BEGIN TRANSACTION;", "count": "SELECT @@ROWCOUNT AS rows_changed;",
              "rollback": "ROLLBACK TRANSACTION;", "commit": "COMMIT TRANSACTION;"},
    "postgresql": {"begin": "BEGIN;", "count": "", "rollback": "ROLLBACK;", "commit": "COMMIT;"},
    "oracle": {"begin": "", "count": "", "rollback": "ROLLBACK;", "commit": "COMMIT;"},
    "sqlite": {"begin": "BEGIN;", "count": "", "rollback": "ROLLBACK;", "commit": "COMMIT;"},
}
COUNT_HINT = {"mssql": "the result grid shows rows_changed", "postgresql": "psql prints UPDATE n or DELETE n",
              "oracle": "SQL*Plus prints n rows updated (or deleted)", "sqlite": "the shell does not print it"}


@dataclass
class FixOption:
    key: str                       # set_value, set_null, delete, clamp, flip_sign, swap, keep_first_clear, ... review
    title: str
    explanation: str
    risk: str                      # low, medium or high
    statement: str = ""            # one SQL statement without a final semicolon; empty = nothing to run
    needs_value: bool = False      # the person must choose a value
    value: object = None           # the value used in the statement
    choices: list = field(default_factory=list)       # values to pick from (allowed_values)
    changes: int | None = None     # rows the statement changes (the failing rows)


@dataclass
class FixSuggestion:
    check_id: str
    check_type: str
    table: str
    columns: list[str]
    failed_rows: int
    summary: str
    options: list[FixOption]
    preview_sql: str = ""          # the first failing rows, so the person can look before running anything
    values_sql: str = ""           # the different bad values, for checks on one column
    notes: list[str] = field(default_factory=list)

    def option(self, key: str) -> FixOption | None:
        return next((o for o in self.options if o.key == key), None)


# ---- small helpers ---------------------------------------------------------------------------

def compile_sql(statement, dialect: str) -> str:
    """The statement as text for one database, with the values written into it."""
    if dialect not in DIALECTS:
        raise ValueError(f"unknown database type '{dialect}' (use {', '.join(DIALECTS)})")
    return str(statement.compile(dialect=DIALECTS[dialect](), compile_kwargs={"literal_binds": True})).strip()


def _column_info(meta: DatabaseMeta | None, full_name: str, name: str):
    found = meta.table(full_name) if meta is not None and full_name else None
    if found is None:
        return None
    return next((c for c in found.columns if c.name.lower() == name.lower()), None)


def _nullable(meta, full_name: str, name: str) -> bool:
    info = _column_info(meta, full_name, name)
    return bool(info and info.nullable)


def _generic(meta, full_name: str, name: str) -> str:
    info = _column_info(meta, full_name, name)
    return info.generic_type if info is not None else "unknown"


def _coerce(value, generic: str):
    """Turn what a person typed into a value of the column's type. Raises ValueError with a plain message."""
    if value is None or (isinstance(value, str) and value.strip() == ""):
        raise ValueError("no value was given")
    if generic == "integer":
        try:
            return int(str(value).strip())
        except ValueError:
            raise ValueError(f"'{value}' is not a whole number") from None
    if generic == "decimal":
        try:
            return Decimal(str(value).strip())
        except InvalidOperation:
            raise ValueError(f"'{value}' is not a number") from None
    if generic == "date":
        if isinstance(value, datetime):
            return value.date()
        if isinstance(value, date):
            return value
        try:
            return date.fromisoformat(str(value).strip())
        except ValueError:
            raise ValueError(f"'{value}' is not a date (write it as 2026-01-31)") from None
    if generic == "timestamp":
        if isinstance(value, datetime):
            return value
        try:
            return datetime.fromisoformat(str(value).strip())
        except ValueError:
            raise ValueError(f"'{value}' is not a date and time (write it as 2026-01-31 12:00:00)") from None
    return str(value)


def default_value(generic: str):
    """A starting value for 'fill the empty values': text and numbers have one, dates must be chosen."""
    return {"string": "UNKNOWN", "integer": 0, "decimal": 0}.get(generic)


def _children(meta: DatabaseMeta | None, full_name: str) -> list[str]:
    """Tables that refer to this table, as 'table (column)', from the scan."""
    if meta is None:
        return []
    return sorted({f"{r.from_table} ({', '.join(r.from_columns)})" for r in meta.relationships
                   if r.to_table.lower() == full_name.lower()})


def _target(check: CheckDef, keys: list[str]):
    schema, name = split_name(check.table)
    names = list(dict.fromkeys([*keys, *check.columns]))
    return table(name, *[column(n) for n in names], schema=schema)


def _failing_rows(check: CheckDef, t, keys: list[str]):
    """An EXISTS condition that is true for exactly the rows that the check reports as failing."""
    query = failing_rows_query(check, key_columns=keys, limit=None)
    sub = query.order_by(None).subquery("f")
    return exists(select(literal(1)).select_from(sub).where(and_(*[sub.c[k] == t.c[k] for k in keys])))


def _risk_note_for_delete(meta, full_name: str) -> str:
    kids = _children(meta, full_name)
    note = "A deleted row cannot be brought back unless you restore a backup."
    if kids:
        note += (" Other tables refer to this table: " + ", ".join(kids) + ". Where the database has a foreign key it "
                 "refuses the delete while such rows exist; where it has none, they are left pointing at nothing.")
    return note


# ---- one function per kind of check ---------------------------------------------------------

def _review(check: CheckDef) -> FixOption:
    return FixOption("review", "Review the rows by hand",
                     "Download the bad rows (page 3), correct them in the system that owns the data, "
                     "then run the checks again. Nothing is changed by the tool.", "low")


def _delete_option(check, t, keys, dialect, meta, changes) -> FixOption:
    statement = compile_sql(delete(t).where(_failing_rows(check, t, keys)), dialect)
    return FixOption("delete", "Delete the failing rows", _risk_note_for_delete(meta, check.table), "high",
                     statement, changes=changes)


def _set_null_option(check, t, keys, dialect, meta, changes, name: str, why: str) -> FixOption | None:
    if not _nullable(meta, check.table, name):
        return None                                       # the column refuses empty values (or the scan is missing)
    statement = compile_sql(update(t).where(_failing_rows(check, t, keys)).values({name: null()}), dialect)
    return FixOption("set_null", f"Clear the value of {name} (set it to empty)", why, "medium", statement,
                     changes=changes)


def _set_value_option(check, t, keys, dialect, meta, changes, name: str, chosen, default, choices=None,
                      why: str = "") -> FixOption:
    generic = _generic(meta, check.table, name)
    option = FixOption("set_value", f"Set {name} to a value you choose", why, "medium", needs_value=True,
                       choices=list(choices or []), changes=changes)
    raw = chosen if chosen not in (None, "") else default
    try:
        value = _coerce(raw, generic) if generic != "unknown" or raw is not None else None
    except ValueError as exc:
        option.explanation = (why + " " if why else "") + f"Choose a value: {exc}."
        return option
    if value is None:
        option.explanation = (why + " " if why else "") + "Choose the value to write."
        return option
    option.value = value
    option.title = f"Set {name} to {value!r}" if not isinstance(value, str) else f"Set {name} to '{value}'"
    statement = update(t).where(_failing_rows(check, t, keys)).values({name: literal(value)})
    option.statement = compile_sql(statement, dialect)
    return option


def _unique_options(check, t, keys, dialect, meta, changes) -> tuple[list[FixOption], list[str]]:
    notes = []
    if len(keys) != 1:
        notes.append("Keeping the first row of each group needs a table with a one-column primary key.")
        return [], notes
    pk = keys[0]
    d = t.alias("d")
    first = select(func.min(d.c[pk])).where(and_(*[d.c[c] == t.c[c] for c in check.columns])).scalar_subquery()
    extra = and_(*[t.c[c].is_not(None) for c in check.columns], t.c[pk] != first)
    options = []
    if len(check.columns) == 1 and _nullable(meta, check.table, check.columns[0]):
        name = check.columns[0]
        options.append(FixOption(
            "keep_first_clear", f"Keep the first row of each group and clear {name} in the others",
            "The row with the lowest key keeps its value; the later rows get an empty value. Nothing is deleted.",
            "medium", compile_sql(update(t).where(extra).values({name: null()}), dialect), changes=changes))
    options.append(FixOption(
        "keep_first_delete", "Keep the first row of each group and delete the others",
        _risk_note_for_delete(meta, check.table), "high", compile_sql(delete(t).where(extra), dialect),
        changes=changes))
    return options, notes


def _range_options(check, t, keys, dialect, meta, changes) -> list[FixOption]:
    p, name = check.params, check.columns[0]
    generic = _generic(meta, check.table, name)
    options = []

    def limit(value):
        return _bound("today" if value == "now" and generic == "date" else value)

    whens = []
    if "min" in p:
        whens.append((t.c[name] < limit(p["min"]), limit(p["min"])))
    if "max" in p:
        whens.append((t.c[name] > limit(p["max"]), limit(p["max"])))
    if whens:
        edges = [f"{p[k]}" for k in ("min", "max") if k in p]
        statement = update(t).where(_failing_rows(check, t, keys)).values({name: case(*whens, else_=t.c[name])})
        options.append(FixOption(
            "clamp", f"Move {name} to the nearest limit ({' / '.join(edges)})",
            "A value below the minimum becomes the minimum, a value above the maximum becomes the maximum. "
            "This hides the real value, so use it when the limit is a good guess.", "medium",
            compile_sql(statement, dialect), changes=changes))
    if p.get("min") == 0 and "max" not in p and generic in NUMBER_TYPES:
        statement = update(t).where(_failing_rows(check, t, keys)).values({name: -t.c[name]})
        options.append(FixOption(
            "flip_sign", f"Flip the sign of {name} (a negative number becomes positive)",
            "Right when the sign was typed the wrong way round (for example a refund stored as a minus). "
            "Wrong when the negative value is real.", "medium", compile_sql(statement, dialect), changes=changes))
    return options


def _compare_options(check, t, keys, dialect, meta, changes) -> list[FixOption]:
    first, second = check.columns
    statement = update(t).where(_failing_rows(check, t, keys)).values({first: t.c[second], second: t.c[first]})
    return [FixOption(
        "swap", f"Swap {first} and {second}",
        f"The two values were probably entered the wrong way round. Each row gets the other column's value "
        f"(the check says {first} {check.params['op']} {second}).", "medium",
        compile_sql(statement, dialect), changes=changes)]


# ---- the suggestion for one failing check ---------------------------------------------------

def suggest_fix(check: CheckDef, result: CheckResult, dialect: str, keys: list[str],
                meta: DatabaseMeta | None = None, values: dict | None = None) -> FixSuggestion:
    """The fix options for one failing check. `keys` is the primary key of the check's table.
    `values` holds what the person chose: {option key: value}."""
    values = values or {}
    suggestion = FixSuggestion(
        check_id=check.id, check_type=check.type, table=check.table, columns=list(check.columns),
        failed_rows=result.failed_rows, options=[],
        summary=(check.description or check.id) + f" ({result.failed_rows:,} rows fail)")
    review = _review(check)
    if check.type not in ROW_TYPES or not check.table:
        suggestion.notes.append({
            "row_count": "This check looks at the size of the table. Find out why rows are missing "
                         "(a failed load, a wrong filter) and reload the data. No statement can fix it.",
            "column_type": "This check looks at how a column is stored. Convert the column only after "
                           "you have looked for values that are not valid for the new type.",
            "custom_sql": "This check runs your own query, so only you know what a fix means.",
        }.get(check.type, "This check does not look at single rows, so no statement is suggested."))
        suggestion.options = [review]
        return suggestion
    if not keys:
        suggestion.notes.append("The table has no primary key, so a statement cannot be aimed at single rows.")
        suggestion.options = [review]
        return suggestion

    t = _target(check, keys)
    n = result.failed_rows
    name = check.columns[0]
    options: list[FixOption] = []
    kind = check.type

    if kind == "not_null" and len(check.columns) > 1:
        suggestion.notes.append("The check covers several columns, so there is no single value to fill in. "
                                "Delete the rows or review them by hand.")
    elif kind == "not_null":
        generic = _generic(meta, check.table, name)
        options.append(_set_value_option(
            check, t, keys, dialect, meta, n, name, values.get("set_value"), default_value(generic),
            why="Fill the empty values with a placeholder, so the column is complete. "
                "The placeholder is not real data: choose one that your reports can recognise."))
    elif kind == "unique":
        found, notes = _unique_options(check, t, keys, dialect, meta, n)
        options += found
        suggestion.notes += notes
    elif kind == "pattern":
        options.append(_set_null_option(
            check, t, keys, dialect, meta, n, name,
            "Values that do not look right are removed, so they cannot mislead anyone. "
            "The right value must be found and entered later."))
    elif kind == "allowed_values":
        allowed = list(check.params["values"])
        options.append(_set_value_option(
            check, t, keys, dialect, meta, n, name, values.get("set_value"), allowed[0] if allowed else None,
            choices=allowed, why="Every wrong value becomes the one you choose from the allowed list. "
                                 "Pick the value that is most likely right, not just the first one."))
        options.append(_set_null_option(check, t, keys, dialect, meta, n, name,
                                        "Wrong values are removed. The right value must be entered later."))
    elif kind == "forbidden_values":
        options.append(_set_null_option(check, t, keys, dialect, meta, n, name,
                                        "The forbidden values are removed. The right value must be entered later."))
    elif kind == "range":
        options += _range_options(check, t, keys, dialect, meta, n)
        options.append(_set_null_option(check, t, keys, dialect, meta, n, name,
                                        "Values outside the limits are removed. The right value must be entered later."))
    elif kind == "referential":
        parent = check.params["ref_table"]
        options.append(_set_null_option(
            check, t, keys, dialect, meta, n, name,
            f"The value that has no matching row in {parent} is removed. The better fix is usually to "
            f"add the missing parent row (see the list of missing values below), which only the owner of "
            f"the data can do."))
        suggestion.notes.append(f"The best fix is often to add the missing rows to {parent}. "
                                f"The list of missing values below shows which ones.")
    elif kind == "column_compare":
        options += _compare_options(check, t, keys, dialect, meta, n)

    if kind != "unique":
        options.append(_delete_option(check, t, keys, dialect, meta, n))
    options = [o for o in options if o is not None]
    options.append(review)
    suggestion.options = options

    preview = failing_rows_query(check, key_columns=keys, limit=PREVIEW_ROWS)
    suggestion.preview_sql = compile_sql(preview, dialect)
    if len(check.columns) == 1 and kind not in ("not_null", "unique"):
        sub = failing_rows_query(check, key_columns=keys, limit=None).order_by(None).subquery("f")
        values_query = select(sub.c[name]).distinct().order_by(sub.c[name]).limit(100)
        suggestion.values_sql = compile_sql(values_query, dialect)
    return suggestion


def suggest_fixes(checks: list[CheckDef], results: list[CheckResult], dialect: str,
                  primary_keys: dict[str, list[str]], meta: DatabaseMeta | None = None,
                  values: dict | None = None) -> list[FixSuggestion]:
    """One suggestion for every check that failed, the one with the most failing rows first.
    `values` is {check id: {option key: value}}."""
    by_id = {c.id: c for c in checks}
    values = values or {}
    out = []
    for result in results:
        check = by_id.get(result.check_id)
        if check is None or result.status != "fail":
            continue
        out.append(suggest_fix(check, result, dialect, primary_keys.get(check.table, []), meta,
                               values.get(check.id)))
    out.sort(key=lambda s: (-s.failed_rows, s.check_id))
    return out


def primary_keys_of(engine: Engine, checks: list[CheckDef]) -> dict[str, list[str]]:
    """{table: primary key columns} for the tables the checks look at (reads the database's catalog)."""
    keys = {}
    for check in checks:
        if check.table and check.table not in keys:
            try:
                keys[check.table] = primary_key(engine, check.table)
            except Exception:
                keys[check.table] = []
    return keys


def bad_values(engine: Engine, check: CheckDef, keys: list[str], limit: int = 100) -> list[tuple]:
    """The different values that fail a check on one column, with how many rows have each: [(value, rows)].
    The most common come first. This reads the database (a SELECT) and changes nothing."""
    if check.type not in ROW_TYPES or len(check.columns) != 1 or not check.table:
        return []
    sub = failing_rows_query(check, key_columns=keys, limit=None).order_by(None).subquery("f")
    name = check.columns[0]
    count = func.count().label("rows")
    query = select(sub.c[name], count).group_by(sub.c[name]).order_by(count.desc(), sub.c[name]).limit(limit)
    with engine.connect() as conn:
        return [tuple(r) for r in conn.execute(query).fetchall()]


# ---- the script a person runs -----------------------------------------------------------------

def _now_text() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _steps(dialect: str) -> list[str]:
    return ["-- BEFORE YOU RUN IT",
            "--   1. Take a backup of the database (or of this table).",
            "--   2. Run the preview query and look at the rows.",
            "--   3. Run the change. The script ends with ROLLBACK, so it undoes itself: look at the row count.",
            "--   4. If the count is what you expect, change the last line to COMMIT and run the script again.",
            f"--      ({COUNT_HINT[dialect]})"]


def make_script(suggestion: FixSuggestion, option: FixOption, dialect: str, generated: str | None = None) -> str:
    """A script for one fix. It previews the rows, makes the change and ends with ROLLBACK."""
    if not option.statement:
        raise ValueError("this option has no statement to run")
    wrap = WRAPPERS[dialect]
    lines = [f"-- Fix suggestion for the check '{suggestion.check_id}' on {suggestion.table}",
             f"-- Option: {option.title}  (risk: {option.risk})",
             f"-- The check reports {suggestion.failed_rows:,} failing rows; this change should touch "
             f"{option.changes if option.changes is not None else 'the same number of'} rows.",
             f"-- Written by the Data Quality Tool on {generated or _now_text()}. The tool has run nothing: you run it.",
             "--", *_steps(dialect), ""]
    if suggestion.preview_sql:
        lines += [f"-- Preview: the first {PREVIEW_ROWS} rows that will be changed", suggestion.preview_sql + ";", ""]
    if wrap["begin"]:
        lines.append(wrap["begin"])
    lines.append(option.statement + ";")
    if wrap["count"]:
        lines.append(wrap["count"])
    lines += [f"-- If the row count is {option.changes if option.changes is not None else 'what you expect'}, "
              f"replace the next line with {wrap['commit']}", wrap["rollback"], ""]
    return "\n".join(lines)


def combined_script(items: list[tuple[FixSuggestion, FixOption]], dialect: str, generated: str | None = None) -> str:
    """One script with the chosen fix of several checks, in one transaction that ends with ROLLBACK."""
    items = [(s, o) for s, o in items if o.statement]
    if not items:
        raise ValueError("no fix with a statement was chosen")
    wrap = WRAPPERS[dialect]
    lines = [f"-- Fix suggestions for {len(items)} check{'s' if len(items) != 1 else ''}",
             f"-- Written by the Data Quality Tool on {generated or _now_text()}. The tool has run nothing: you run it.",
             "-- The statements run in this order. A fix can change what a later one finds (a value moved to 0 may break",
             "-- a 'not zero' check), so a later row count can differ from the expected one.",
             "--", *_steps(dialect), ""]
    if wrap["begin"]:
        lines.append(wrap["begin"])
    for number, (suggestion, option) in enumerate(items, start=1):
        lines += ["", f"-- {number}. {suggestion.check_id} on {suggestion.table}: {option.title} (risk: {option.risk}, "
                      f"expected rows: {option.changes if option.changes is not None else 'unknown'})",
                  option.statement + ";"]
        if wrap["count"]:
            lines.append(wrap["count"])
    lines += ["", f"-- If every row count is what you expect, replace the next line with {wrap['commit']}",
              wrap["rollback"], ""]
    return "\n".join(lines)
