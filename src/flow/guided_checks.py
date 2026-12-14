"""The small rules behind steps 4 and 5 of the second guided page (src/ui/guided_checks.py), kept out of the page so they
can be tested.

    check_rows(suggestions, ticked, manual, tables)     one line per check: on or off, its name, where, how serious
    apply_check_rows(suggestions, ticked, manual, rows) what the person edited in that list, written back into the checks
    set_all_checks(suggestions, ticked, manual, on, tables)   turn every shown check on or off
    check_names(checks)                                 {check id: the name the person sees}
    result_rows(results, names)                         the answer of a run, with names, the failing ones first
    suggested_fix(suggestion)                           the fix to start from: the gentlest one that needs no value
    outcome_rows(before, now, names)                    for every check that failed first: how many rows, before and after

The name of a check is its description (a sentence such as "opened_on should not be in the future."). It is saved in
the job file with the rest of the check, so a name you changed comes back when the job is opened.
"""
from __future__ import annotations

from src.checks.definition import SEVERITIES, CheckDef
from src.checks.suggest import Suggestion, signature
from src.ui.logic import CHECK_LABELS

RISK_ORDER = {"low": 0, "medium": 1, "high": 2}
STATUS_ORDER = {"fail": 0, "error": 1, "pass": 2}


def _listed(suggestions: list[Suggestion], ticked: dict[str, bool], manual: list[CheckDef]) -> list[tuple[CheckDef, bool, bool]]:
    """(check, is it on, did the person build it) for every check, as selected_checks() would take them."""
    yours = {signature(c) for c in manual}
    rows = [(s.check, bool(ticked.get(s.check.id, True)), False) for s in suggestions if signature(s.check) not in yours]
    return rows + [(c, bool(c.enabled), True) for c in manual]


def check_rows(suggestions: list[Suggestion], ticked: dict[str, bool], manual: list[CheckDef],
               tables: list[str] | None = None) -> list[dict]:
    rows = []
    for check, on, _mine in _listed(suggestions, ticked, manual):
        if tables and check.table not in tables:
            continue
        rows.append({"id": check.id, "on": on, "name": check.description or check.id, "table": check.table or "(your SQL)",
                     "column": ", ".join(check.columns) or "(whole table)", "kind": CHECK_LABELS.get(check.type, check.type),
                     "severity": check.severity, "allowed %": float(check.threshold_pct)})
    return rows


def apply_check_rows(suggestions: list[Suggestion], ticked: dict[str, bool], manual: list[CheckDef], rows: list[dict]) -> bool:
    """Write the edited list back. Returns True when something that changes a result changed (on or off, how serious,
    how many failing rows are allowed): a name alone does not."""
    listed = {check.id: (check, mine) for check, _on, mine in _listed(suggestions, ticked, manual)}
    changed = False
    for row in rows:
        found = listed.get(row.get("id"))
        if found is None:
            continue
        check, mine = found
        name = str(row.get("name") or "").strip()
        if name:
            check.description = name
        severity = row.get("severity")
        if severity in SEVERITIES and severity != check.severity:
            check.severity, changed = severity, True
        try:
            allowed = float(row.get("allowed %"))
        except (TypeError, ValueError):
            allowed = check.threshold_pct
        if 0 <= allowed <= 100 and allowed != check.threshold_pct:
            check.threshold_pct, changed = allowed, True
        on = bool(row.get("on"))
        if mine:
            changed |= check.enabled != on
            check.enabled = on
        else:
            changed |= bool(ticked.get(check.id, True)) != on
            ticked[check.id] = on
    return changed


def set_all_checks(suggestions: list[Suggestion], ticked: dict[str, bool], manual: list[CheckDef], on: bool,
                   tables: list[str] | None = None) -> None:
    for check, _on, mine in _listed(suggestions, ticked, manual):
        if tables and check.table not in tables:
            continue
        if mine:
            check.enabled = on
        else:
            ticked[check.id] = on


def check_names(checks: list[CheckDef]) -> dict[str, str]:
    return {c.id: c.description or c.id for c in checks}


def result_rows(results: list, names: dict[str, str]) -> list[dict]:
    ordered = sorted(results, key=lambda r: (STATUS_ORDER.get(r.status, 9), -(r.failed_rows or 0), r.check_id))
    return [{"status": r.status.upper(), "check": names.get(r.check_id, r.description or r.check_id), "table": r.table,
             "failed rows": r.failed_rows, "failed %": r.failed_pct, "rows checked": r.total_rows, "problem": r.error or ""}
            for r in ordered]


def suggested_fix(suggestion) -> str:
    """The key of the fix to start from: the gentlest one that runs without a value from the person. "" if there is none."""
    usable = [o for o in suggestion.options if o.key != "review" and o.statement and not o.needs_value]
    if not usable:
        return ""
    return min(usable, key=lambda o: RISK_ORDER.get(o.risk, 3)).key


def outcome_rows(before: list, now: list, names: dict[str, str]) -> list[dict]:
    """One line for every check that failed in `before`: its failing rows then and now, and what became of it."""
    after = {r.check_id: r for r in now}
    rows = []
    for r in sorted((r for r in before if r.status == "fail"), key=lambda r: (-(r.failed_rows or 0), r.check_id)):
        later = after.get(r.check_id)
        if later is None:
            result, left = "not run again", ""
        else:
            left = later.failed_rows
            result = {"pass": "fixed", "fail": "still fails"}.get(later.status, "could not run")
        rows.append({"check": names.get(r.check_id, r.description or r.check_id), "table": r.table, "failed rows before": r.failed_rows,
                     "failed rows now": left, "result": result})
    return rows
