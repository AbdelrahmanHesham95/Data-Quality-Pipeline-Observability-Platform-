"""Checks made easy: every kind of check from a form, your own SQL, and choosing by kind of check.

The guided page already suggests checks and lets you tick them per column. This module adds what the page needs for
the rest:

    sql_tables(sql)               the tables a SQL check names, written as {schema.table}
    point_sql_at_staging(...)     the same SQL with each {schema.table} replaced by its copy in staging
    try_sql(...)                  run a SQL check on a small sample first: how many rows it finds, and which
    run_flow_checks(...)          run the ticked checks on the staging copy, SQL checks included
    kind_summary(...)             per kind of check: how many are suggested and how many are on
    columns_on(...)               the columns of a table that have at least one check on
    only_kinds(...)               tick the checks of some kinds and untick all the others

A SQL check is a SELECT that returns the BAD rows, one failure per row returned. It reads the staging copy, so a table
is written as {schema.table} with the name it has in the source, for example

    SELECT * FROM {core.account} WHERE balance < 0

and the page points it at the copy. A SQL check is run and reported on the staging copy. It cannot reject single
rows in the move, because the rows it returns are not tied to one table's key.
"""
from __future__ import annotations

import re
from dataclasses import replace

from src.checks.definition import CheckDef, validate
from src.checks.runner import CheckResult, run_check
from src.checks.suggest import Suggestion
from src.flow.checkpick import WHOLE_TABLE
from src.staging.stage import run_staging_checks
from src.ui.logic import CHECK_LABELS

PLACEHOLDER = re.compile(r"\{([A-Za-z0-9_$#]+\.[A-Za-z0-9_$#]+)\}")


def sql_tables(sql: str) -> list[str]:
    """The tables written as {schema.table} in the SQL, in order, without repeats."""
    return list(dict.fromkeys(PLACEHOLDER.findall(sql or "")))


def _staged_name(staged: dict[str, str], table: str) -> str | None:
    """The staging name of a source table (the match ignores upper and lower case)."""
    for name, copy_name in staged.items():
        if name.lower() == table.lower():
            return copy_name
    return None


def point_sql_at_staging(sql: str, staged: dict[str, str]) -> tuple[str | None, str]:
    """(the SQL for the staging copy, "") or (None, why it cannot be used)."""
    found = sql_tables(sql)
    if not found:
        return None, ("custom SQL does not say which copied table it reads. Write {schema.table} where a table name "
                      "goes, for example {core.customer}, and it is pointed at the staging copy")
    missing = [t for t in found if _staged_name(staged, t) is None]
    if missing:
        return None, f"{', '.join(missing)} is not in the staging copy (copied tables: {', '.join(sorted(staged)) or 'none'})"
    return PLACEHOLDER.sub(lambda m: _staged_name(staged, m.group(1)), sql), ""


def _point_check(check: CheckDef, staged: dict[str, str]) -> tuple[CheckDef | None, str]:
    sql, why = point_sql_at_staging(check.params.get("sql", ""), staged)
    if sql is None:
        return None, why
    table = check.table
    if table:
        table = _staged_name(staged, table)
        if table is None:
            return None, f"{check.table} is not staged"
    return replace(check, table=table or "", params={**check.params, "sql": sql}), ""


def try_sql(staging, sql: str, staged: dict[str, str], sample_rows: int = 5) -> dict:
    """Run a SQL check on the staging copy and say what it found. Never raises.

    Returns {"ok", "problem", "bad_rows", "columns", "rows", "tables"}. The rows are the first few bad rows."""
    tables = sql_tables(sql)
    probe = CheckDef(id="try_it", type="custom_sql", params={"sql": (sql or "").strip()})
    problems = validate(probe)
    if problems:
        return {"ok": False, "problem": "; ".join(problems), "tables": tables}
    pointed, why = _point_check(probe, staged)
    if pointed is None:
        return {"ok": False, "problem": why, "tables": tables}
    result = run_check(staging, pointed, None, sample_limit=sample_rows)
    if result.status == "error":
        return {"ok": False, "problem": result.error, "tables": tables}
    shown = result.to_dict()
    return {"ok": True, "problem": "", "bad_rows": result.failed_rows, "columns": shown["sample_columns"],
            "rows": shown["sample_rows"], "tables": tables}


def run_flow_checks(staging, checks: list[CheckDef], staged: dict[str, str],
                    progress=None) -> tuple[list[CheckResult], list[tuple[str, str]], list[CheckDef]]:
    """Run the checks on the staging copy, SQL checks included.

    Returns (results, [(check id, why a check was left out)], the checks that were run), like run_staging_checks."""
    plain = [c for c in checks if c.type != "custom_sql"]
    sqls = [c for c in checks if c.type == "custom_sql" and c.enabled]
    total = len([c for c in plain if c.enabled]) + len(sqls)

    def inner(done, _total, result):
        if progress:
            progress(done, total, result)

    results, left_out, ran = run_staging_checks(staging, plain, staged, inner if progress else None)
    results, ran = list(results), list(ran)
    for check in sqls:
        pointed, why = _point_check(check, staged)
        if pointed is None:
            left_out.append((check.id, why))
            continue
        result = run_check(staging, pointed, None)
        results.append(result)
        ran.append(pointed)
        if progress:
            progress(len(results), total, result)
    return results, left_out, ran


def kind_summary(suggestions: list[Suggestion], ticked: dict[str, bool]) -> list[dict]:
    """One line per kind of check that is suggested: how many, and how many are on."""
    rows = {}
    for s in suggestions:
        line = rows.setdefault(s.check.type, {"kind": s.check.type, "label": CHECK_LABELS.get(s.check.type, s.check.type),
                                              "suggested": 0, "on": 0})
        line["suggested"] += 1
        line["on"] += bool(ticked.get(s.check.id, True))
    return sorted(rows.values(), key=lambda r: r["label"])


def only_kinds(suggestions: list[Suggestion], ticked: dict[str, bool], kinds: list[str]) -> int:
    """Tick the suggested checks of these kinds and untick all the others. Returns how many ticks changed."""
    changed = 0
    for s in suggestions:
        wanted = s.check.type in kinds
        if ticked.get(s.check.id, True) != wanted:
            changed += 1
        ticked[s.check.id] = wanted
    return changed


def columns_on(table: str, suggestions: list[Suggestion], ticked: dict[str, bool]) -> set[str]:
    """The columns of a table that have at least one suggested check on (a check on the whole table counts as
    the line "(the whole table)"). A column whose checks are only partly on, because you chose by kind of check, still counts."""
    return {(s.check.columns[0] if s.check.columns else WHOLE_TABLE) for s in suggestions
            if s.check.table == table and ticked.get(s.check.id, True)}
