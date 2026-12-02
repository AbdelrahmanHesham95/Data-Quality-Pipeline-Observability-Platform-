"""Transformations: small, named changes made to the values of a table while it moves from staging to the target.

A transformation is data, like a check: a file (YAML) that says WHAT to change, never HOW. It is checked
against the real columns before anything is written, so a mistake is explained in words and no half-changed
table is left behind. Example (src/staging/packs/bankdemo_transforms.yml has a longer one):

    tables:
      core.customer:
        columns:                          # the changes to the values, in this order
          email: [trim, lower, empty_to_null]
          phone: [digits_only]
          full_name: [trim, title]
        rename: {full_name: customer_name}  # new names for columns
        drop: [national_id]                 # columns that do not move
        add: {source_system: BANKDEMO, loaded_at: $now}   # new columns with a fixed value ($now = the time of the move)

The changes (the name is the whole text of the change, or a name and a value):

    trim  upper  lower  title  empty_to_null  digits_only     text columns only
    replace: [find, with]                                       text columns: every find becomes with
    default: value                                              an empty value becomes this value
    map: {old: new, ...}                                        text and whole-number columns: listed values change
    round: 2                                                    decimal columns: round to this many decimals
    abs                                                         number columns: remove the minus sign

A key column (the primary key) can be renamed but never changed or dropped: it is how a row is recognised.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import yaml
from sqlalchemy import Boolean, Column, Date, DateTime, Integer, Numeric, String
from sqlalchemy import types as satypes

NOW = "$now"
TEXT_OPS = ("trim", "upper", "lower", "title", "empty_to_null", "digits_only", "replace")
NO_ARGUMENT = ("trim", "upper", "lower", "title", "empty_to_null", "digits_only", "abs")
OPS = TEXT_OPS + ("default", "map", "round", "abs")
PARTS = ("columns", "rename", "drop", "add")
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*$")


class TransformError(ValueError):
    """The transformation file has mistakes. The message lists all of them in plain words."""


@dataclass
class TableTransform:
    table: str = ""
    columns: dict[str, list[tuple[str, object]]] = field(default_factory=dict)    # column -> [(change, argument)]
    rename: dict[str, str] = field(default_factory=dict)
    drop: list[str] = field(default_factory=list)
    add: dict[str, object] = field(default_factory=dict)

    @property
    def empty(self) -> bool:
        return not (self.columns or self.rename or self.drop or self.add)


# ---- reading the file --------------------------------------------------------------------

def _one_change(table: str, column: str, item, errors: list[str]):
    where = f"{table}.{column}"
    if isinstance(item, str):
        if item not in OPS:
            errors.append(f"{where}: '{item}' is not a known change (choose from: {', '.join(OPS)})")
        elif item not in NO_ARGUMENT:
            errors.append(f"{where}: '{item}' needs a value, for example {item}: ...")
        else:
            return item, None
        return None
    if isinstance(item, dict) and len(item) == 1:
        (name, argument), = item.items()
        if name not in OPS:
            errors.append(f"{where}: '{name}' is not a known change (choose from: {', '.join(OPS)})")
        elif name in NO_ARGUMENT:
            errors.append(f"{where}: '{name}' takes no value")
        elif name == "replace" and not (isinstance(argument, list) and len(argument) == 2
                                        and all(isinstance(a, str) for a in argument) and argument[0] != ""):
            errors.append(f"{where}: replace needs two texts, [find, with], and find must not be empty")
        elif name == "map" and not (isinstance(argument, dict) and argument):
            errors.append(f"{where}: map needs at least one pair, {{old: new}}")
        elif name == "round" and not (isinstance(argument, int) and not isinstance(argument, bool)
                                      and 0 <= argument <= 10):
            errors.append(f"{where}: round needs a whole number from 0 to 10")
        elif name == "default" and (argument is None or isinstance(argument, (list, dict))):
            errors.append(f"{where}: default needs a single value")
        else:
            return name, argument
        return None
    errors.append(f"{where}: each change is a name, or a name with a value (for example default: UNKNOWN)")
    return None


def parse_transforms(data) -> dict[str, TableTransform]:
    """{table: TableTransform} from the content of a transformation file. The columns are not looked at yet."""
    errors: list[str] = []
    tables = (data or {}).get("tables") if isinstance(data, dict) else None
    if not isinstance(tables, dict):
        raise TransformError("the file must start with 'tables:' and list the tables to change")
    found = {}
    for table, spec in tables.items():
        spec = spec or {}
        if not isinstance(table, str) or "." not in table:
            errors.append(f"'{table}': a table is written schema.table, for example core.customer")
            continue
        if not isinstance(spec, dict) or set(spec) - set(PARTS):
            errors.append(f"{table}: it may hold only {', '.join(PARTS)}")
            continue
        tt = TableTransform(table)
        columns = spec.get("columns") or {}
        if not isinstance(columns, dict):
            errors.append(f"{table}: columns must list a column and its changes")
            columns = {}
        for column, items in columns.items():
            if not isinstance(items, list) or not items:
                errors.append(f"{table}.{column}: write the changes as a list, for example [trim, lower]")
                continue
            parsed = [_one_change(table, str(column), item, errors) for item in items]
            tt.columns[str(column)] = [p for p in parsed if p]
        rename = spec.get("rename") or {}
        if not isinstance(rename, dict) or not all(isinstance(v, str) and NAME.match(v) for v in rename.values()):
            errors.append(f"{table}: rename must be {{old: new}} and a new name may use only letters, digits and _")
        else:
            tt.rename = {str(k): v for k, v in rename.items()}
        drop = spec.get("drop") or []
        if not isinstance(drop, list):
            errors.append(f"{table}: drop must be a list of column names")
        else:
            tt.drop = [str(d) for d in drop]
        add = spec.get("add") or {}
        if not isinstance(add, dict) or not all(NAME.match(str(k)) and _constant_type(v) is not None
                                                for k, v in add.items()):
            errors.append(f"{table}: add must be {{name: value}}, a name of letters, digits and _, and a text, a number, "
                          f"a date, true/false or {NOW}")
        else:
            tt.add = {str(k): v for k, v in add.items()}
        found[table] = tt
    if errors:
        raise TransformError("; ".join(errors))
    return found


def load_transforms(path: str) -> dict[str, TableTransform]:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as exc:
        raise TransformError(f"the file {path} cannot be read: {exc.strerror or exc}") from None
    try:
        return parse_transforms(yaml.safe_load(text))
    except yaml.YAMLError:
        raise TransformError(f"the file {path} is not valid YAML") from None


# ---- types -------------------------------------------------------------------------------

def kind_of(sa_type) -> str:
    """text, int, decimal, date, datetime, bool or other."""
    if isinstance(sa_type, satypes.String):
        return "text"
    if isinstance(sa_type, satypes.Boolean):
        return "bool"
    if isinstance(sa_type, satypes.Integer):
        return "int"
    if isinstance(sa_type, satypes.Numeric):
        return "decimal"
    if isinstance(sa_type, satypes.DateTime):
        return "datetime"
    if isinstance(sa_type, satypes.Date):
        return "date"
    return "other"


def _constant_type(value):
    """The column type for a fixed value written in an 'add', or None when the value is not allowed."""
    if value == NOW:
        return DateTime()
    if isinstance(value, bool):
        return Boolean()
    if isinstance(value, int):
        return Integer()
    if isinstance(value, float):
        return Numeric(18, 6)
    if isinstance(value, datetime):
        return DateTime()
    if isinstance(value, date):
        return Date()
    if isinstance(value, str):
        return String(255)
    return None


def coerce(value, kind: str):
    """A value from the file as the column needs it. Raises ValueError with a plain message."""
    try:
        if kind == "text":
            return str(value)
        if kind == "int":
            if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
                raise ValueError
            return int(value)
        if kind == "decimal":
            if isinstance(value, bool):
                raise ValueError
            return Decimal(str(value))
        if kind == "date":
            return value.date() if isinstance(value, datetime) else value if isinstance(value, date) \
                else date.fromisoformat(str(value))
        if kind == "datetime":
            return value if isinstance(value, datetime) else datetime(value.year, value.month, value.day) \
                if isinstance(value, date) else datetime.fromisoformat(str(value))
        if kind == "bool":
            if isinstance(value, bool):
                return value
            if str(value).lower() in ("true", "false"):
                return str(value).lower() == "true"
    except Exception:
        pass
    raise ValueError(f"'{value}' does not fit a column of kind {kind}")


# ---- the changes as functions ------------------------------------------------------------

def _text_only(fn):
    return lambda v: fn(v) if isinstance(v, str) else v


def _make(name: str, argument, kind: str, where: str, problems: list[str]):
    """The function for one change, or None (with a problem written down) when it does not fit the column."""
    if name in TEXT_OPS and kind != "text":
        problems.append(f"{where}: {name} works on text columns, but this column holds {kind}")
        return None
    if name == "trim":
        return _text_only(str.strip)
    if name == "upper":
        return _text_only(str.upper)
    if name == "lower":
        return _text_only(str.lower)
    if name == "title":
        return _text_only(str.title)
    if name == "empty_to_null":
        return _text_only(lambda v: v if v.strip() else None)
    if name == "digits_only":
        return _text_only(lambda v: "".join(ch for ch in v if ch.isdigit()))
    if name == "replace":
        find, new = argument
        return _text_only(lambda v: v.replace(find, new))
    if kind == "other":
        problems.append(f"{where}: {name} does not work on this kind of column")
        return None
    if name == "default":
        try:
            value = coerce(argument, kind)
        except ValueError as exc:
            problems.append(f"{where}: default: {exc}")
            return None
        return lambda v: value if v is None else v
    if name == "map":
        if kind not in ("text", "int"):
            problems.append(f"{where}: map works on text and whole-number columns, but this column holds {kind}")
            return None
        try:
            pairs = {str(k): coerce(v, kind) for k, v in argument.items()}
        except ValueError as exc:
            problems.append(f"{where}: map: {exc}")
            return None
        return lambda v: v if v is None else pairs.get(str(v), v)
    if name == "round":
        if kind != "decimal":
            problems.append(f"{where}: round works on decimal columns, but this column holds {kind}")
            return None
        step = Decimal(1).scaleb(-argument)
        return lambda v: v if v is None else (v.quantize(step, rounding=ROUND_HALF_UP) if isinstance(v, Decimal)
                                              else round(v, argument))
    if name == "abs":
        if kind not in ("int", "decimal"):
            problems.append(f"{where}: abs works on number columns, but this column holds {kind}")
            return None
        return lambda v: v if v is None else abs(v)
    problems.append(f"{where}: unknown change {name}")
    return None


# ---- a transformation made ready for one table -------------------------------------------

@dataclass
class Prepared:
    table: str
    problems: list[str] = field(default_factory=list)
    out_columns: list = field(default_factory=list, repr=False)      # the columns of the target table
    key_names: list[str] = field(default_factory=list)               # the key columns, under their new names
    out_names: dict = field(default_factory=dict)                    # source column -> name in the target (kept columns)
    touched: set = field(default_factory=set)                        # columns whose values change, or that are dropped
    lines: list[str] = field(default_factory=list)                   # what is done, in words
    _plan: list = field(default_factory=list, repr=False)            # [(index, out name, [functions])]
    _add: dict = field(default_factory=dict, repr=False)

    def apply(self, values: list, now: datetime) -> dict:
        """The row as the target needs it, from the values in the order of the staging columns."""
        row = {}
        for index, name, funcs in self._plan:
            value = values[index]
            for fn in funcs:
                value = fn(value)
            row[name] = value
        for name, constant in self._add.items():
            row[name] = now if constant == NOW else constant
        return row


def prepare(tt: TableTransform | None, columns: list[tuple[str, satypes.TypeEngine]], keys: list[str],
            table: str = "") -> Prepared:
    """Check the transformation against the real columns and make it ready. Problems are listed, never raised."""
    tt = tt or TableTransform(table)
    done = Prepared(table or tt.table)
    names = [n for n, _ in columns]
    kinds = {n: kind_of(t) for n, t in columns}
    where = lambda c: f"{done.table}.{c}"                               # noqa: E731
    for column in [*tt.columns, *tt.drop, *tt.rename]:
        if column not in kinds:
            done.problems.append(f"{where(column)}: this column does not exist in the staged table")
    for column in tt.drop:
        if column in keys:
            done.problems.append(f"{where(column)}: a key column cannot be dropped")
    funcs: dict[str, list] = {}
    for column, changes in tt.columns.items():
        if column not in kinds:
            continue
        if column in keys:
            done.problems.append(f"{where(column)}: a key column cannot be changed (it can be renamed)")
            continue
        if column in tt.drop:
            done.problems.append(f"{where(column)}: it is dropped, so it cannot also be changed")
            continue
        funcs[column] = [fn for fn in (_make(n, a, kinds[column], where(column), done.problems) for n, a in changes)
                         if fn]
    kept = [n for n in names if n not in tt.drop]
    out = {n: tt.rename.get(n, n) for n in kept}
    seen: set[str] = set()
    for source_name, out_name in out.items():
        if out_name.lower() in seen:
            done.problems.append(f"{where(source_name)}: the name {out_name} is used twice in the target table")
        seen.add(out_name.lower())
    for name in tt.add:
        if name.lower() in seen:
            done.problems.append(f"{done.table}: the added column {name} has the name of a column that already exists")
        seen.add(name.lower())
    done.out_names = out
    done.key_names = [out[k] for k in keys if k in out]
    done.touched = {c for c in [*tt.columns, *tt.drop] if c in kinds}
    done._plan = [(names.index(n), out[n], funcs.get(n, [])) for n in kept]
    done._add = dict(tt.add)
    types = dict(columns)
    done.out_columns = [Column(out[n], types[n], nullable=n not in keys, autoincrement=False) for n in kept]
    done.out_columns += [Column(name, _constant_type(value), nullable=True) for name, value in tt.add.items()]
    for column, changes in tt.columns.items():
        done.lines.append(f"{column}: " + ", ".join(n if a is None else f"{n} {a}" for n, a in changes))
    done.lines += [f"rename {a} to {b}" for a, b in tt.rename.items()]
    done.lines += [f"drop {d}" for d in tt.drop]
    done.lines += [f"add {k} = {v}" for k, v in tt.add.items()]
    return done


def now_utc() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)
