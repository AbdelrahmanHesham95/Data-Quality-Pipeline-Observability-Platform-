"""A check is data: a small record that says WHAT to test, not HOW.

Checks live in YAML files ("check packs"). This module loads them and
validates them, so a typo is caught with a clear message before anything
touches a database.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import yaml

SEVERITIES = ("info", "warning", "error")
OPERATORS = ("<", "<=", ">", ">=", "=", "!=")
RELATIVE_TIMES = ("now", "today")

# For every check type: how many columns it needs and which parameters.
#   columns : (minimum, maximum) number of columns
#   required: parameters that must be present
#   optional: parameters that may be present
CHECK_TYPES = {
    "not_null":         {"columns": (1, 99), "required": [],                         "optional": []},
    "unique":           {"columns": (1, 99), "required": [],                         "optional": []},
    "pattern":          {"columns": (1, 1),  "required": ["like"],                   "optional": []},
    "allowed_values":   {"columns": (1, 1),  "required": ["values"],                 "optional": []},
    "forbidden_values": {"columns": (1, 1),  "required": ["values"],                 "optional": []},
    "range":            {"columns": (1, 1),  "required": [],                         "optional": ["min", "max"]},
    "referential":      {"columns": (1, 1),  "required": ["ref_table", "ref_column"], "optional": []},
    "column_compare":   {"columns": (2, 2),  "required": ["op"],                     "optional": []},
    "row_count":        {"columns": (0, 0),  "required": [],                         "optional": ["min", "max"]},
    "column_type":      {"columns": (1, 99), "required": ["expected"],               "optional": []},
    "custom_sql":       {"columns": (0, 0),  "required": ["sql"],                    "optional": []},
}


class CheckConfigError(ValueError):
    """Raised when a check pack contains mistakes. The message lists all of them."""


@dataclass
class CheckDef:
    id: str
    type: str
    table: str = ""                       # "schema.table" ("" for some custom checks)
    columns: list[str] = field(default_factory=list)
    params: dict = field(default_factory=dict)
    severity: str = "warning"
    threshold_pct: float = 0.0            # share of failing rows that is still tolerated
    description: str = ""
    enabled: bool = True


def _is_time_value(value) -> bool:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return True
    if isinstance(value, str):
        if value in RELATIVE_TIMES:
            return True
        try:
            datetime.fromisoformat(value)
            return True
        except ValueError:
            return False
    return hasattr(value, "isoformat")            # YAML turns 2026-01-01 into a date


def validate(check: CheckDef) -> list[str]:
    """Return a list of problems (an empty list means the check is fine)."""
    problems = []
    spec = CHECK_TYPES.get(check.type)
    if not check.id or not str(check.id).replace("_", "").replace("-", "").isalnum():
        problems.append("id must be letters, digits, _ or -")
    if spec is None:
        problems.append(f"unknown type '{check.type}' (choose from: {', '.join(CHECK_TYPES)})")
        return problems
    if check.severity not in SEVERITIES:
        problems.append(f"severity '{check.severity}' must be one of {', '.join(SEVERITIES)}")
    if not 0 <= check.threshold_pct <= 100:
        problems.append("threshold_pct must be between 0 and 100")

    needs_table = check.type != "custom_sql"
    if needs_table and check.table.count(".") != 1:
        problems.append(f"table '{check.table}' must look like schema.table")

    low, high = spec["columns"]
    if not low <= len(check.columns) <= high:
        wanted = f"exactly {low}" if low == high else f"{low} to {high}"
        problems.append(f"needs {wanted} column(s), got {len(check.columns)}")
    for name in spec["required"]:
        if name not in check.params:
            problems.append(f"missing parameter '{name}'")
    for name in check.params:
        if name not in spec["required"] + spec["optional"]:
            problems.append(f"unknown parameter '{name}'")

    p = check.params
    if "values" in p and (not isinstance(p["values"], list) or not p["values"]):
        problems.append("'values' must be a non-empty list")
    if "op" in p and p["op"] not in OPERATORS:
        problems.append(f"op '{p['op']}' must be one of {' '.join(OPERATORS)}")
    if "ref_table" in p and str(p["ref_table"]).count(".") != 1:
        problems.append("ref_table must look like schema.table")
    for bound in ("min", "max"):
        if bound in p and not _is_time_value(p[bound]):
            problems.append(f"{bound} must be a number, a date, 'now' or 'today'")
    if check.type in ("range", "row_count") and not ("min" in p or "max" in p):
        problems.append("give at least one of min or max")
    if check.type == "custom_sql":
        text = str(p.get("sql", "")).strip().lower()
        if not (text.startswith("select") or text.startswith("with")):
            problems.append("sql must be a SELECT statement")
    return problems


def parse_checks(data: dict) -> list[CheckDef]:
    """Turn the content of a pack (already read from YAML) into CheckDef objects."""
    if not isinstance(data, dict) or not isinstance(data.get("checks"), list):
        raise CheckConfigError("the file must contain a list called 'checks'")
    checks, problems, seen = [], [], set()
    for position, raw in enumerate(data["checks"], start=1):
        if not isinstance(raw, dict):
            problems.append(f"check #{position}: must be a block of key: value lines")
            continue
        known = {"id", "type", "table", "columns", "params", "severity",
                 "threshold_pct", "description", "enabled"}
        extra = set(raw) - known
        # parameters may be written beside the other keys; they are collected here
        params = dict(raw.get("params") or {})
        for key in extra:
            params[key] = raw[key]
        check = CheckDef(
            id=str(raw.get("id", "")), type=str(raw.get("type", "")),
            table=str(raw.get("table", "")), columns=list(raw.get("columns") or []),
            params=params, severity=str(raw.get("severity", "warning")),
            threshold_pct=float(raw.get("threshold_pct", 0)),
            description=str(raw.get("description", "")),
            enabled=bool(raw.get("enabled", True)),
        )
        label = check.id or f"#{position}"
        if check.id in seen:
            problems.append(f"{label}: the id is used twice")
        seen.add(check.id)
        problems += [f"{label}: {p}" for p in validate(check)]
        checks.append(check)
    if problems:
        raise CheckConfigError("\n".join(problems))
    return checks


def load_checks(path: str | Path) -> list[CheckDef]:
    """Read a check pack from a YAML file."""
    with open(path, encoding="utf-8") as f:
        return parse_checks(yaml.safe_load(f))
