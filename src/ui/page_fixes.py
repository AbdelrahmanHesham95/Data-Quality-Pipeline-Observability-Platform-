"""Page 9: suggested fixes for the checks that failed, as SQL scripts you review and run yourself.

The tool never changes the database it checks (its login is read only). For every failing check this page
offers a few ways to fix the rows, shows which rows would change, and writes the chosen fix as a script for
SQL Server, PostgreSQL or Oracle. The script shows a preview, runs the change inside a transaction and ends with
ROLLBACK: you read the row count, change the last word to COMMIT and run it again.
"""
from __future__ import annotations

import pandas as pd
import streamlit as st

from src.fixes.suggest import (DIALECTS, ROW_TYPES, bad_values, combined_script, make_script, primary_keys_of,
                               suggest_fix)
from src.results.csv_export import hide, load_bad_rows
from src.results.masking import default_policy
from src.ui import state

SKIP = "skip"
RISK = {"low": "low risk", "medium": "medium risk", "high": "HIGH risk"}


def render() -> None:
    st.title("9. Fix suggestions")
    if state.need_scan():
        return
    results = state.get("results")
    if results is None:
        st.info("Run the checks first: open **3. Run** in the sidebar. Fixes are suggested for the checks that fail.")
        return
    checks = {c.id: c for c in state.get("ran_checks")}
    failing = [r for r in results if r.status == "fail" and r.failed_rows and r.check_id in checks]
    if not failing:
        st.success("No check failed in the last run, so there is nothing to fix.")
        return
    meta = state.get("meta")

    st.write("For every failing check you can choose a fix. The tool **does not change your database**: it writes the "
             "fix as a SQL script, and you review it and run it yourself, in your own tool, with a login that may write. "
             "The script changes nothing until you decide: it ends with `ROLLBACK`.")
    c1, c2 = st.columns([1, 2])
    default = list(DIALECTS).index(meta.dialect) if meta.dialect in DIALECTS else 0
    dialect = c1.selectbox("Write the SQL for", list(DIALECTS), index=default, key="fx_dialect",
                           help="The database where you will run the script.")
    real = c2.checkbox("Show real values in the previews (sensitive columns are hidden by default)", value=False,
                       key="fx_real")
    policy = None if real else default_policy()

    keys = _keys(checks, failing)
    fixable = [r for r in failing if checks[r.check_id].type in ROW_TYPES]
    others = [r for r in failing if checks[r.check_id].type not in ROW_TYPES]
    st.write(f"**{len(failing)} checks failed.** {len(fixable)} look at single rows, so a statement can fix them. "
             f"Open one, pick the fix you want, and it is added to the script at the bottom.")

    picked = []
    for result in sorted(fixable, key=lambda r: (-r.failed_rows, r.check_id)):
        with st.expander(f"{result.check_id}   ({result.failed_rows:,} failing rows, {result.table})"):
            found = _one(checks[result.check_id], result, dialect, keys, meta, policy)
            if found:
                picked.append(found)
    for result in others:
        suggestion = suggest_fix(checks[result.check_id], result, dialect, [], meta)
        with st.expander(f"{result.check_id}   ({result.table}: no statement can fix this)"):
            st.write(suggestion.summary)
            st.info(" ".join(suggestion.notes))

    st.divider()
    st.subheader("The script")
    _script(picked, dialect)


def _keys(checks, failing) -> dict:
    """{table: primary key columns}, read once per run."""
    run_id = state.get("run_info").run_id
    cache = state.get("fix_cache")
    if not cache or cache["run_id"] != run_id:
        found = primary_keys_of(state.get("engine"), [checks[r.check_id] for r in failing])
        cache = {"run_id": run_id, "keys": found}
        state.put(fix_cache=cache)
    return cache["keys"]


def _label(option) -> str:
    return f"{option.title}   [{RISK[option.risk]}]"


def _one(check, result, dialect, keys, meta, policy):
    """Draw one failing check. Returns (suggestion, option) when a fix with a statement is chosen."""
    cid = check.id
    suggestion = suggest_fix(check, result, dialect, keys.get(check.table, []), meta)
    st.write(suggestion.summary)
    for note in suggestion.notes:
        st.info(note)

    by_key = {o.key: o for o in suggestion.options}
    chosen = st.radio("Fix", [SKIP, *by_key], key=f"fx_opt_{cid}",
                      format_func=lambda k: "Do not include a fix for this check" if k == SKIP else _label(by_key[k]))
    if chosen == SKIP:
        _rows(check, result, policy)
        return None
    option = by_key[chosen]
    st.write(option.explanation)
    if option.needs_value:
        suggestion, option = _value(check, result, dialect, keys, meta, suggestion, option)
    if option.key == "delete" or option.key == "keep_first_delete":
        st.warning("Deleting cannot be undone once you COMMIT. Take a backup first.")
    _rows(check, result, policy)
    if not option.statement:
        return None
    st.caption(f"This statement changes {option.changes:,} rows.")
    with st.expander("The SQL for this fix"):
        st.code(make_script(suggestion, option, dialect), language="sql")
    st.download_button("Download this fix as a .sql file", make_script(suggestion, option, dialect),
                       file_name=f"fix_{cid}.sql", mime="text/plain", key=f"fx_dl_{cid}")
    return suggestion, option


def _value(check, result, dialect, keys, meta, suggestion, option):
    """Ask for the value to write, then rebuild the suggestion with what was typed."""
    cid = check.id
    key = f"fx_val_{cid}"
    if option.choices:
        index = option.choices.index(option.value) if option.value in option.choices else 0
        typed = st.selectbox("Set it to", option.choices, index=index, key=key)
    else:
        typed = st.text_input("Value to write", value="" if option.value is None else str(option.value), key=key,
                              help="Text, a number or a date such as 2026-01-31, as the column needs.")
    suggestion = suggest_fix(check, result, dialect, keys.get(check.table, []), meta, {"set_value": typed})
    option = suggestion.option("set_value")
    if not option.statement:
        st.warning(option.explanation)
    return suggestion, option


def _rows(check, result, policy) -> None:
    """The first failing rows and the different bad values (read only)."""
    with st.expander("Rows that would change"):
        try:
            loaded = load_bad_rows(state.get("engine"), check, result, limit=20)
        except Exception as exc:
            st.error("The rows could not be read: " + " ".join(str(getattr(exc, "orig", exc)).split())[:250])
            return
        columns, rows, hidden = hide(result.table, loaded["columns"], loaded["rows"], policy)
        if hidden:
            st.caption("Hidden: " + ", ".join(f"{c} ({m})" for c, m in hidden.items()))
        st.dataframe(pd.DataFrame(rows, columns=columns), hide_index=True)
        if len(check.columns) == 1 and check.type not in ("not_null", "unique"):
            if policy is not None:
                st.caption("The list of different bad values is shown when you switch on real values above.")
            else:
                values = bad_values(state.get("engine"), check, state.get("fix_cache")["keys"].get(check.table, []))
                if values:
                    st.write("The different bad values and how many rows have each:")
                    st.dataframe(pd.DataFrame(values, columns=[check.columns[0], "rows"]), hide_index=True)


def _script(picked, dialect) -> None:
    if not picked:
        st.info("Choose a fix in one of the checks above. The script for all the fixes you chose appears here.")
        return
    rows = sum(o.changes or 0 for _, o in picked)
    st.write(f"**{len(picked)} {'fix is' if len(picked) == 1 else 'fixes are'}** in the script, in this order, in one transaction. "
             f"Together they change up to **{rows:,}** rows.")
    script = combined_script(picked, dialect)
    st.code(script, language="sql")
    st.download_button("Download the script (.sql)", script, file_name="fixes.sql", mime="text/plain", key="fx_dl_all",
                       type="primary")
    st.markdown("**How to use it**")
    st.markdown("1. Take a backup of the database.\n"
                "2. Open the script in your SQL tool, with a login that may change data. This tool's login cannot.\n"
                "3. Run it. It ends with `ROLLBACK`, so nothing stays changed. Check the row counts.\n"
                "4. If they are right, change `ROLLBACK` to `COMMIT` at the end and run it again.\n"
                "5. Come back to **3. Run** and run the checks again: the fixed checks should now pass.")
