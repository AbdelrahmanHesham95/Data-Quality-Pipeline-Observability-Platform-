"""Fixing what the checks found, inside the flow.

Phase 10 suggests, for every failing check, a few ways to fix the rows (fill in a value, clear it, move it to the
nearest limit, swap two columns, keep the first of a group, delete the rows), each as a SQL statement. In the guided
flow those statements are aimed at the STAGING COPY, never at the source: the copy is yours to change, and the
source is only read. The warehouse then receives the fixed rows.

    FixChoice(check, option, value)       "for this check, use this fix (with this value)": saved in the job file
    fix_suggestions(...)                  the fix suggestions of the failing checks, for the staging copy
    preview_fix(...)                      how many rows a fix would change, without changing anything (it is rolled back)
    apply_fixes(...)                      make the chosen fixes on the staging copy, one transaction each
    fix_and_recheck(...)                  apply the chosen fixes, then run the checks again

A fix is chosen per check, not as a list of rows, so the same choice works when the job runs again on new data: each
time, the fix is aimed at the rows that fail then.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.engine import Engine

from src.checks.definition import CheckDef
from src.checks.runner import CheckResult
from src.checks.sqlgen import split_name
from src.fixes.suggest import DIALECTS, FixSuggestion, primary_keys_of, suggest_fix, suggest_fixes
from src.flow.check_forms import run_flow_checks
from src.inspector.model import DatabaseMeta


@dataclass
class FixChoice:
    check: str                       # the id of the check
    option: str                      # the key of the fix option: set_value, set_null, clamp, delete, ...
    value: object = None             # the value, for the options that ask for one

    def to_dict(self) -> dict:
        body = {"check": self.check, "option": self.option}
        if self.value is not None:
            body["value"] = self.value
        return body

    @staticmethod
    def from_dict(data) -> "FixChoice":
        if not isinstance(data, dict) or not isinstance(data.get("check"), str) or not isinstance(data.get("option"), str):
            raise ValueError("a fix must look like {check: <check id>, option: <fix>}")
        extra = sorted(set(data) - {"check", "option", "value"})
        if extra:
            raise ValueError(f"a fix for {data['check']} has unknown part(s): {', '.join(extra)}")
        return FixChoice(data["check"], data["option"], data.get("value"))


def staged_meta(small: DatabaseMeta | None, staged: dict[str, str]) -> DatabaseMeta | None:
    """The scan of the picked tables, with each table named as its copy in staging (types and nullability stay)."""
    if small is None:
        return None
    mapped = copy.deepcopy(small)
    for table in mapped.tables:
        name = staged.get(table.full_name)
        if name:
            table.schema, table.name = split_name(name)
    return mapped


def _dialect(staging: Engine) -> str | None:
    name = staging.dialect.name
    return name if name in DIALECTS else None


def fix_suggestions(staging: Engine, ran: list[CheckDef], results: list[CheckResult],
                    small: DatabaseMeta | None = None, staged: dict[str, str] | None = None,
                    choices: list[FixChoice] | None = None) -> list[FixSuggestion]:
    """One suggestion for each failing check, most failing rows first. `ran` are the checks as they ran on the copy.

    Returns [] for a database that has no fix statements (Teradata)."""
    dialect = _dialect(staging)
    if dialect is None:
        return []
    values: dict = {}
    for choice in choices or []:
        if choice.value is not None:
            values.setdefault(choice.check, {})[choice.option] = choice.value
    return suggest_fixes(ran, results, dialect, primary_keys_of(staging, ran), staged_meta(small, staged or {}), values)


def run_option(staging: Engine, statement: str, commit: bool) -> int:
    """Run one fix statement in a transaction. With commit=False it is rolled back: a preview. Returns the rows changed."""
    with staging.connect() as conn:
        trans = conn.begin()
        try:
            changed = conn.execute(text(statement.replace(":", "\\:"))).rowcount      # a colon in a value is not a parameter
        except Exception:
            trans.rollback()
            raise
        if commit:
            trans.commit()
        else:
            trans.rollback()
    return int(changed) if changed is not None and changed >= 0 else 0


def preview_fix(staging: Engine, ran: list[CheckDef], results: list[CheckResult], choice: FixChoice,
                small: DatabaseMeta | None = None, staged: dict[str, str] | None = None) -> tuple[int | None, str]:
    """(rows the fix would change, "") or (None, why it cannot be previewed). Nothing is changed."""
    check = next((c for c in ran if c.id == choice.check), None)
    result = next((r for r in results if r.check_id == choice.check and r.status == "fail"), None)
    dialect = _dialect(staging)
    if check is None or result is None or dialect is None:
        return None, "that check does not fail now"
    values = {choice.option: choice.value} if choice.value is not None else {}
    suggestion = suggest_fix(check, result, dialect, primary_keys_of(staging, [check]).get(check.table, []),
                             staged_meta(small, staged or {}), values)
    option = suggestion.option(choice.option)
    if option is None or not option.statement:
        return None, (option.explanation if option is not None and option.explanation else
                      "this fix needs a value, or does not apply to this check")
    try:
        return run_option(staging, option.statement, commit=False), ""
    except Exception as exc:
        return None, " ".join(str(getattr(exc, "orig", exc)).split())[:250]


def apply_fixes(staging: Engine, suggestions: list[FixSuggestion], choices: list[FixChoice]) -> list[dict]:
    """Make the chosen fixes on the staging copy, in the order chosen. One line per fix says what happened."""
    by_check = {s.check_id: s for s in suggestions}
    rows = []
    for choice in choices:
        line = {"check": choice.check, "fix": choice.option, "rows changed": 0, "status": "", "note": ""}
        rows.append(line)
        suggestion = by_check.get(choice.check)
        if suggestion is None:
            line.update(status="skipped", note="the check does not fail, so there is nothing to fix")
            continue
        option = suggestion.option(choice.option)
        if option is None or not option.statement:
            line.update(status="skipped", note="this fix does not apply to the check, or it needs a value")
            continue
        line["fix"] = option.title
        try:
            line.update(status="fixed", **{"rows changed": run_option(staging, option.statement, commit=True)})
        except Exception as exc:
            line.update(status="failed", note=" ".join(str(getattr(exc, "orig", exc)).split())[:250])
    return rows


def fix_and_recheck(staging: Engine, checks: list[CheckDef], staged: dict[str, str], first: tuple,
                    choices: list[FixChoice], small: DatabaseMeta | None = None, progress=None) -> tuple:
    """Apply the chosen fixes to the failing checks of `first` (the answer of run_flow_checks), then run the checks again.

    Returns (results, left_out, ran, fix_rows): the answer of the second run, and what each fix did."""
    results, _left_out, ran = first
    suggestions = fix_suggestions(staging, ran, results, small, staged, choices)
    fix_rows = apply_fixes(staging, suggestions, choices)
    again, left_out, ran_again = run_flow_checks(staging, checks, staged, progress)
    return again, left_out, ran_again, fix_rows
