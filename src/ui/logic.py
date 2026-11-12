"""Everything the pages need that is NOT drawing: easy to test without a browser.

The pages (page_*.py) only draw and call these functions. That split keeps the
web part thin, and lets scripts/check_ui_logic.py test the rules in a second.
"""
from __future__ import annotations

import re

import yaml

from src.checks.definition import CheckDef, validate
from src.checks.runner import CheckResult
from src.checks.suggest import Suggestion, signature, to_yaml
from src.inspector.model import DatabaseMeta, Table

CHECK_LABELS = {
    "not_null": "Must be filled in",
    "unique": "Must be different in every row",
    "pattern": "Must match a pattern",
    "allowed_values": "Only these values are allowed",
    "forbidden_values": "These values are not allowed",
    "range": "Must be inside a range",
    "referential": "Must exist in another table",
    "column_compare": "Two columns must compare in a way",
    "row_count": "Table must have enough rows",
    "column_type": "Column must have the right type",
    "custom_sql": "Custom SQL (the rows it returns are the failures)",
}
LABEL_TO_TYPE = {v: k for k, v in CHECK_LABELS.items()}

# How the "build your own" form asks for each check type.
#   columns: "none", "one", "two" or "many"      params: (name, label, kind, help)
BUILDER = {
    "not_null": {"columns": "many", "params": []},
    "unique": {"columns": "many", "params": []},
    "pattern": {"columns": "one", "params": [
        ("like", "Pattern", "text", "Use % for any text and _ for one character, for example %@%.%")]},
    "allowed_values": {"columns": "one", "params": [
        ("values", "Allowed values", "list", "Separate values with commas, for example ACTIVE, DORMANT, CLOSED")]},
    "forbidden_values": {"columns": "one", "params": [
        ("values", "Values that are not allowed", "list", "Separate values with commas, for example 0, -1")]},
    "range": {"columns": "one", "params": [
        ("min", "Smallest allowed", "bound", "A number, a date such as 2020-01-01, now or today. Leave empty for no limit."),
        ("max", "Largest allowed", "bound", "A number, a date, now or today. Leave empty for no limit.")]},
    "referential": {"columns": "one", "params": [
        ("ref_table", "Table that must contain the value", "table", ""),
        ("ref_column", "Column in that table", "ref_column", "")]},
    "column_compare": {"columns": "two", "params": [
        ("op", "The first column must be ... the second", "operator",
         "For a start and an end date: pick the end first, then the start, and choose >=")]},
    "row_count": {"columns": "none", "params": [
        ("min", "Fewest rows allowed", "int", "Leave empty for no limit"),
        ("max", "Most rows allowed", "int", "Leave empty for no limit")]},
    "column_type": {"columns": "many", "params": [
        ("expected", "The column must be one of these types", "types", "")]},
    "custom_sql": {"columns": "none", "params": [
        ("sql", "A SELECT that returns the BAD rows", "sql", "One SELECT statement. Every row it returns counts as one failure.")]},
}
STATUS_ORDER = {"fail": 0, "error": 1, "pass": 2, "skipped": 3}


def short_type(native_type: str) -> str:
    """'varchar(100) collate "SQL_Latin1..."' becomes 'varchar(100)'."""
    return re.split(r"\s+collate\s", (native_type or "").strip(), flags=re.I)[0]


# ---- showing what the scan found ---------------------------------------------

def tables_overview(meta: DatabaseMeta) -> list[dict]:
    return [{"table": t.full_name, "kind": t.kind, "columns": len(t.columns),
             "rows": t.row_count, "primary key": ", ".join(t.primary_key)}
            for t in sorted(meta.tables, key=lambda t: t.full_name)]


def columns_overview(table: Table) -> list[dict]:
    out = []
    for c in table.columns:
        p = c.profile
        out.append({"column": c.name, "type": short_type(c.native_type), "kind": c.generic_type,
                    "key": "PK" if c.is_primary_key else "", "nullable": "yes" if c.nullable else "no",
                    "empty %": round(p.null_pct, 2) if p else None,
                    "distinct": p.distinct if p else None})
    return out


def column_choices(table: Table) -> dict[str, str]:
    """{column name: label for a picker}, such as 'email  (string)'."""
    return {c.name: f"{c.name}  ({c.generic_type})" for c in table.columns}


# ---- suggestions and the selection --------------------------------------------

def suggestion_rows(suggestions: list[Suggestion], ticked: dict[str, bool]) -> list[dict]:
    return [{"use": ticked.get(s.check.id, True), "table": s.check.table,
             "columns": ", ".join(s.check.columns), "check": CHECK_LABELS[s.check.type],
             "why": s.reason, "severity": s.check.severity, "basis": s.basis, "id": s.check.id}
            for s in suggestions]


def selected_checks(suggestions: list[Suggestion], ticked: dict[str, bool],
                    manual: list[CheckDef]) -> list[CheckDef]:
    """Ticked suggestions plus checks built by hand. A check you build replaces a
    suggestion about the same thing (same type, table, columns and bounds)."""
    yours = {signature(c) for c in manual}
    chosen = [s.check for s in suggestions
              if ticked.get(s.check.id, True) and signature(s.check) not in yours]
    return chosen + list(manual)


def selection_rows(checks: list[CheckDef], manual: list[CheckDef]) -> list[dict]:
    by_hand = {c.id for c in manual}
    return [{"id": c.id, "table": c.table, "columns": ", ".join(c.columns),
             "check": CHECK_LABELS[c.type], "severity": c.severity,
             "allowed failing %": c.threshold_pct, "source": "built by you" if c.id in by_hand else "suggested"}
            for c in checks]


def checks_yaml(suggestions: list[Suggestion], ticked: dict[str, bool], manual: list[CheckDef],
                pack: str = "my_checks") -> str:
    """The current selection written as a check pack that load_checks() reads back."""
    chosen = selected_checks(suggestions, ticked, manual)
    reasons = {s.check.id: s for s in suggestions}
    wrapped = [reasons.get(c.id) or Suggestion(c, "added by hand in the web page", "manual") for c in chosen]
    return to_yaml(wrapped, pack)


def apply_threshold(checks: list[CheckDef], percent: float) -> list[CheckDef]:
    """Copies of the checks that tolerate up to `percent` % failing rows (0 means none)."""
    from dataclasses import replace
    return [replace(c, threshold_pct=float(percent)) if c.threshold_pct == 0 and percent else c for c in checks]


# ---- building one check by hand ---------------------------------------------------

def parse_bound(text: str):
    """'' -> None, 'now' -> 'now', '5' -> 5, '2.5' -> 2.5, anything else stays text."""
    s = str(text or "").strip()
    if not s:
        return None
    if s.lower() in ("now", "today"):
        return s.lower()
    for kind in (int, float):
        try:
            return kind(s)
        except ValueError:
            pass
    return s


def parse_list(text: str, numeric: bool = False) -> list:
    items = [p.strip() for p in str(text or "").split(",") if p.strip()]
    if not numeric:
        return items
    out = []
    for item in items:
        value = parse_bound(item)
        out.append(value if isinstance(value, (int, float)) else item)
    return out


def make_id(table: str, columns: list[str], check_type: str, taken: set[str]) -> str:
    base = "manual_" + re.sub(r"[^a-z0-9]+", "_", "_".join([table, *columns, check_type]).lower()).strip("_")
    name, n = base, 2
    while name in taken:
        name, n = f"{base}_{n}", n + 1
    return name


def build_manual_check(check_type: str, table: str, columns: list[str], raw: dict,
                       severity: str, threshold_pct: float, description: str,
                       taken_ids: set[str], numeric: bool = False) -> tuple[CheckDef | None, list[str]]:
    """Make a CheckDef from what the form collected. Returns (check, []) or (None, problems)."""
    spec = BUILDER.get(check_type)
    if spec is None:
        return None, [f"unknown check type '{check_type}'"]
    params, problems = {}, []
    for name, label, kind, _help in spec["params"]:
        value = raw.get(name)
        if kind == "list":
            params[name] = parse_list(value, numeric)
        elif kind == "bound":
            if parse_bound(value) is not None:
                params[name] = parse_bound(value)
        elif kind == "int":
            if str(value or "").strip():
                try:
                    params[name] = int(str(value).strip())
                except ValueError:
                    problems.append(f"{label} must be a whole number")
        elif kind == "types":
            params[name] = list(value or [])
        elif kind == "sql":
            params[name] = str(value or "").strip()
        elif value not in (None, ""):
            params[name] = value
    if problems:
        return None, problems
    cols = list(columns)
    label = CHECK_LABELS[check_type]
    check = CheckDef(
        id=make_id(table, cols, check_type, taken_ids), type=check_type, table=table, columns=cols,
        params=params, severity=severity, threshold_pct=float(threshold_pct),
        description=description.strip() or (f"{', '.join(cols)}: {label.lower()}." if cols else f"{label}."))
    problems = validate(check)
    return (None, problems) if problems else (check, [])


# ---- showing results -------------------------------------------------------------

def results_rows(results: list[CheckResult]) -> list[dict]:
    ordered = sorted(results, key=lambda r: (STATUS_ORDER.get(r.status, 9), r.check_id))
    return [{"status": r.status.upper(), "check": r.check_id, "table": r.table,
             "columns": ", ".join(r.columns), "type": CHECK_LABELS.get(r.check_type, r.check_type),
             "failed rows": r.failed_rows, "failed %": r.failed_pct, "allowed %": r.threshold_pct,
             "rows checked": r.total_rows, "ms": r.duration_ms, "problem": r.error or ""}
            for r in ordered]


def masked_sample(result: CheckResult, policy) -> tuple[list[str], list[list]]:
    """The sample of bad rows for the screen: hidden by the policy, or real if policy is None."""
    if policy is None:
        return list(result.sample_columns), [list(r) for r in result.sample_rows]
    return policy.apply(result.table, result.sample_columns, result.sample_rows)


def load_pack_text(text: str) -> list[CheckDef]:
    """Read an uploaded YAML check pack. Raises CheckConfigError listing every mistake."""
    from src.checks.definition import parse_checks
    return parse_checks(yaml.safe_load(text))
