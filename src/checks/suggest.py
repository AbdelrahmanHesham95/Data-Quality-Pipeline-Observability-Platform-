"""Suggest checks from what the scan found, so nobody writes a pack by hand.

Every suggestion comes with a reason, so a person can decide whether to keep
it. Four kinds of evidence are used:

    structure     what the database already guarantees (we skip those: a
                  primary key, a NOT NULL column, a declared foreign key or a
                  CHECK constraint can never be broken, so testing them is noise)
    relationship  links the scanner inferred between tables
    profile       what the data looks like (needs scan(..., profile=True))
    name          what a column is called (email, amount, birth_date, ...)

Suggestions are a starting point, not the truth: a check that fails on your
data is either a real problem or a rule that does not fit, and you decide.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

import yaml

from src.checks.definition import CheckDef
from src.inspector.model import DatabaseMeta, Table

MIN_ROWS = 100              # smaller tables are too small to learn from
NULL_MAX_PCT = 20.0         # more empty than this and "should be filled" is a guess
RARE_PCT = 1.0              # a value used by less than this share is "rare"
MAX_CATEGORIES = 20         # more distinct values than this is not a category list
UNIQUE_RATIO = 0.9          # an id-like column must be at least this distinct

NON_NEGATIVE_WORDS = {"amount", "balance", "price", "quantity", "qty",
                      "salary", "fee", "total", "principal"}
NON_ZERO_WORDS = {"amount", "price"}
PAST_WORDS = {"birth", "created", "opened", "txn", "transaction",
              "registered", "joined", "hired", "issued"}
UNIQUE_NAMES = {"national_id", "nid", "ssn", "passport", "iban", "tax_id"}
EMAIL_WORDS = {"email", "mail"}
DATE_PAIRS = (("start", "end"), ("begin", "end"), ("from", "to"),
              ("open", "close"), ("opened", "closed"))
NUMBER_TYPES = ("decimal", "integer")
DATE_TYPES = ("date", "timestamp")

SEVERITY = {"unique": "error", "referential": "error", "column_compare": "error"}


@dataclass
class Suggestion:
    check: CheckDef
    reason: str          # the evidence, in plain words
    basis: str           # structure, relationship, profile or name


def _words(name: str) -> set[str]:
    return set(re.split(r"[^a-z0-9]+", name.lower())) - {""}


def _rows(table: Table) -> int | None:
    if table.row_count:
        return table.row_count
    seen = [c.profile.rows for c in table.columns if c.profile]
    return max(seen) if seen else None


def _enforced_unique(table: Table) -> set[str]:
    """Single columns the database already keeps unique."""
    names = set(table.primary_key) if len(table.primary_key) == 1 else set()
    names |= {u[0] for u in table.unique_constraints if len(u) == 1}
    names |= {i.columns[0] for i in table.indexes if i.unique and len(i.columns) == 1}
    return {n.lower() for n in names}


def _covered_by_constraint(table: Table, column: str) -> bool:
    pattern = re.compile(rf"\b{re.escape(column)}\b", re.I)
    return any(pattern.search(c.definition) for c in table.check_constraints)


def _make(table: Table, kind: str, columns: list[str], params: dict,
          description: str, reason: str, basis: str, severity: str | None = None) -> Suggestion:
    check = CheckDef(id="", type=kind, table=table.full_name, columns=columns,
                     params=params, severity=severity or SEVERITY.get(kind, "warning"),
                     description=description)
    return Suggestion(check, reason, basis)


# ---- one small function per kind of suggestion --------------------------

def rule_row_count(table, meta, min_rows):
    rows = _rows(table)
    if not rows:
        return []
    return [_make(table, "row_count", [], {"min": 1},
                  f"{table.full_name} should not be empty.",
                  f"{rows} rows today; fails if the table ever becomes empty", "profile")]


def rule_not_null(table, meta, min_rows):
    out = []
    for col in table.columns:
        p = col.profile
        if col.nullable and not col.is_primary_key and p and p.rows and 0 < p.null_pct <= NULL_MAX_PCT:
            out.append(_make(table, "not_null", [col.name], {},
                             f"{col.name} should be filled in.",
                             f"{p.null_count} of {p.rows} rows ({p.null_pct:.2f}%) are empty; the rest are filled",
                             "profile"))
    return out


def rule_unique(table, meta, min_rows):
    out = []
    enforced = _enforced_unique(table)
    for col in table.columns:
        name = col.name.lower()
        if name in enforced or not (name in UNIQUE_NAMES or name.endswith(("_number", "_no"))):
            continue
        p = col.profile
        if p and p.distinct is not None and p.non_null:
            if p.distinct / p.non_null < UNIQUE_RATIO:
                continue                                 # clearly not an identifier
            repeated = p.non_null - p.distinct
            reason = ("every value is different today" if repeated == 0
                      else f"{repeated} repeated values among {p.non_null} filled rows")
        else:
            reason = "the name looks like an identifier and the database does not enforce it"
        out.append(_make(table, "unique", [col.name], {},
                         f"{col.name} should be different in every row.", reason, "name"))
    return out


def rule_email(table, meta, min_rows):
    return [_make(table, "pattern", [c.name], {"like": "%_@_%.%"},
                  f"{c.name} should look like name@host.domain.",
                  "the column name says it holds email addresses", "name")
            for c in table.columns
            if c.generic_type == "string" and _words(c.name) & EMAIL_WORDS]


def rule_non_negative(table, meta, min_rows):
    return [_make(table, "range", [c.name], {"min": 0},
                  f"{c.name} should not be negative.",
                  "amounts and balances are normally zero or more", "name")
            for c in table.columns
            if c.generic_type in NUMBER_TYPES and not c.is_primary_key
            and _words(c.name) & NON_NEGATIVE_WORDS]


def rule_non_zero(table, meta, min_rows):
    return [_make(table, "forbidden_values", [c.name], {"values": [0]},
                  f"{c.name} should not be zero.",
                  "an amount or price of exactly 0 is usually a mistake", "name")
            for c in table.columns
            if c.generic_type in NUMBER_TYPES and not c.is_primary_key
            and _words(c.name) & NON_ZERO_WORDS]


def rule_not_future(table, meta, min_rows):
    return [_make(table, "range", [c.name], {"max": "now"},
                  f"{c.name} should not be in the future.",
                  "birth, creation and transaction dates cannot be later than now",
                  "name", severity="error")
            for c in table.columns
            if c.generic_type in DATE_TYPES and _words(c.name) & PAST_WORDS]


def rule_date_order(table, meta, min_rows):
    out = []
    have = {c.name.lower(): c for c in table.columns if c.generic_type in DATE_TYPES}
    for first, second in DATE_PAIRS:
        for name, col in have.items():
            parts = re.split(r"(_)", name)
            if first not in parts:
                continue
            other = "".join(second if p == first else p for p in parts)
            if other in have:
                out.append(_make(table, "column_compare", [have[other].name, col.name], {"op": ">="},
                                 f"{have[other].name} should not be before {col.name}.",
                                 f"{col.name} and {have[other].name} look like a start and an end",
                                 "name", severity="error"))
    return out


def rule_referential(table, meta, min_rows):
    out = []
    for rel in meta.relationships:
        if (rel.from_table.lower() != table.full_name.lower() or rel.declared
                or len(rel.from_columns) != 1 or len(rel.to_columns) != 1):
            continue                    # declared links are enforced by the database
        out.append(_make(table, "referential", list(rel.from_columns),
                         {"ref_table": rel.to_table, "ref_column": rel.to_columns[0]},
                         f"Every {rel.from_columns[0]} must exist in {rel.to_table}.",
                         f"inferred link (confidence {rel.confidence:.2f}): {rel.evidence}",
                         "relationship"))
    return out


def rule_allowed_values(table, meta, min_rows):
    out = []
    linked = {c.lower() for r in meta.relationships if r.from_table.lower() == table.full_name.lower()
              for c in r.from_columns}
    for col in table.columns:
        p = col.profile
        if (col.generic_type != "string" or col.is_primary_key or not p or col.name.lower() in linked
                or _covered_by_constraint(table, col.name) or p.non_null < min_rows
                or not p.distinct or not 2 <= p.distinct <= MAX_CATEGORIES
                or len(p.top_values) != p.distinct):
            continue
        keep = [v for v, n in p.top_values if n * 100.0 / p.non_null >= RARE_PCT]
        rare = [(v, n) for v, n in p.top_values if n * 100.0 / p.non_null < RARE_PCT]
        if len(keep) < 2:
            continue
        reason = f"{len(keep)} common values"
        if rare:
            reason += "; rare and would fail: " + ", ".join(f"{v} ({n} rows)" for v, n in rare)
        out.append(_make(table, "allowed_values", [col.name], {"values": keep},
                         f"{col.name} should be one of: {', '.join(keep)}.", reason, "profile"))
    return out


def rule_column_type(table, meta, min_rows):
    out = []
    for col in table.columns:
        if col.generic_type != "string":
            continue
        words = _words(col.name)
        if words & NON_NEGATIVE_WORDS:
            out.append(_make(table, "column_type", [col.name], {"expected": ["decimal", "integer"]},
                             f"{col.name} should hold numbers.",
                             f"the name says it is an amount but it is stored as {col.native_type}", "name"))
        elif "date" in words or words & (PAST_WORDS - {"txn", "transaction"}):
            out.append(_make(table, "column_type", [col.name], {"expected": ["date", "timestamp"]},
                             f"{col.name} should hold dates.",
                             f"the name says it is a date but it is stored as {col.native_type}", "name"))
    return out


RULES = (rule_row_count, rule_not_null, rule_unique, rule_email, rule_non_negative,
         rule_non_zero, rule_not_future, rule_date_order, rule_referential,
         rule_allowed_values, rule_column_type)


def suggest_checks(meta: DatabaseMeta, only: set[str] | None = None,
                   min_rows: int = MIN_ROWS) -> list[Suggestion]:
    """Suggest checks for every table. `only` keeps just some check types."""
    out: list[Suggestion] = []
    for table in sorted(meta.tables, key=lambda t: t.full_name):
        if table.kind != "table":
            continue
        for rule in RULES:
            out += rule(table, meta, min_rows)
    if only:
        out = [s for s in out if s.check.type in only]
    used: set[str] = set()
    for s in out:                                       # give every check a readable, unique id
        c = s.check
        base = re.sub(r"[^a-z0-9]+", "_", "_".join([c.table, *c.columns, c.type]).lower()).strip("_")
        name, n = base, 2
        while name in used:
            name, n = f"{base}_{n}", n + 1
        used.add(name)
        c.id = name
    return out


def signature(check: CheckDef) -> tuple:
    """What a check is about, ignoring its id. Used to compare two packs."""
    bounds = tuple(k for k in ("min", "max") if k in check.params) if check.type == "range" else ()
    return (check.type, check.table.lower(), tuple(sorted(c.lower() for c in check.columns)), bounds)


def to_yaml(suggestions: list[Suggestion], pack: str = "suggested") -> str:
    """Write suggestions as a check pack that load_checks() can read."""
    lines = [f"# Suggested checks. Delete or edit any you do not want.", f"pack: {pack}", "checks:"]
    for s in suggestions:
        c = s.check
        body = {"id": c.id, "type": c.type}
        if c.table:
            body["table"] = c.table
        if c.columns:
            body["columns"] = c.columns
        if c.params:
            body["params"] = c.params
        body.update(severity=c.severity, description=c.description)
        lines.append("")
        lines.append(f"  # why ({s.basis}): {' '.join(s.reason.split())}")
        text = yaml.safe_dump([body], default_flow_style=None, sort_keys=False, width=10000)
        lines += ["  " + line for line in text.rstrip().splitlines()]
    return "\n".join(lines) + "\n"
