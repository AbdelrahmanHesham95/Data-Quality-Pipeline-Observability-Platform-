"""Steps 4 and 5 of the second guided page (src/ui/page_guided.py): the checks, and the fixes for what failed.

Step 4 is one list of every check, with a tick to run it, a name you can change, how serious a failure is, and how many
failing rows are still allowed. Step 5 shows the checks that failed, each with the fix we suggest already chosen, how
many rows it would change, and one button that makes the fixes and runs the checks again.
"""
from __future__ import annotations

import pandas as pd
import streamlit as st

from src.checks.definition import SEVERITIES
from src.flow.check_forms import run_flow_checks
from src.flow.checkpick import profile_staged, suggestions_for
from src.flow.fixes import FixChoice, fix_and_recheck, fix_suggestions, preview_fix
from src.flow.guided import grid_key
from src.flow.guided_checks import apply_check_rows, check_names, check_rows, outcome_rows, result_rows, set_all_checks, \
    suggested_fix
from src.results.masking import default_policy
from src.ui import page_flow as old
from src.ui.logic import masked_sample, selected_checks

COLUMNS = ["id", "on", "name", "table", "column", "kind", "severity", "allowed %"]


# ---- 4. checks -------------------------------------------------------------------------------------------

def checks_step(flow: dict, go_on) -> None:
    st.subheader("4. Which checks should run?")
    if not flow["staged"]:
        return st.info("Copy the tables first (step 3).")
    stg, sel = flow["stg"], flow["sel"]
    if flow["suggestions"] is None:
        with st.spinner("Looking at the copy to suggest checks..."):
            small = sel.narrow(flow["meta"])
            profile_staged(stg["engine"], small, flow["staged"])
            flow.update(small=small, suggestions=suggestions_for(small, sel), ticked={}, check_run=None)
            flow["version"] += 1
    suggestions, ticked, manual = flow["suggestions"], flow["ticked"], flow["manual"]
    st.write("These checks are suggested from the structure and the data of the copy. Turn off the ones you do not want, "
             "and change a name to something your team understands: the name is saved with the check.")
    tables = st.multiselect("Show the checks of", sorted(flow["staged"]), key="gd_check_tables", placeholder="All tables")
    shown = check_rows(suggestions, ticked, manual, tables)
    everything = bool(shown) and all(r["on"] for r in shown)
    if st.checkbox(f"Run all {len(shown)} shown checks", value=everything, disabled=not shown) != everything:
        set_all_checks(suggestions, ticked, manual, not everything, tables)
        flow["check_run"] = None
        flow["version"] += 1
        st.rerun()
    grid = pd.DataFrame(shown, columns=COLUMNS).set_index("id")
    edited = st.data_editor(
        grid, key=grid_key("gd_checks", flow["version"], [r["id"] for r in shown]), hide_index=True,
        disabled=["table", "column", "kind"],
        column_config={"on": st.column_config.CheckboxColumn("Run", width="small"),
                       "name": st.column_config.TextColumn("Name (you can change it)", width="large", required=True),
                       "kind": st.column_config.TextColumn("What it checks"),
                       "severity": st.column_config.SelectboxColumn("If it fails", options=list(SEVERITIES), required=True),
                       "allowed %": st.column_config.NumberColumn("Allowed failing %", min_value=0.0, max_value=100.0,
                                                                  step=0.5, format="%.1f")})
    if apply_check_rows(suggestions, ticked, manual, edited.reset_index().to_dict("records")):
        flow["check_run"] = None
        old._forget_from(flow, "checks")
        st.rerun()                                          # so the tick above the list shows the new state
    with st.expander("Add a check of your own (any kind, or your own SQL)"):
        old._add_check(flow)
    checks = selected_checks(suggestions, ticked, manual)
    run = flow["check_run"]
    label = f"Run {len(checks)} checks" if run is None else f"Run {len(checks)} checks again"
    if st.button(label, type="primary" if run is None else "secondary", key="gd_run", disabled=not checks):
        bar = st.progress(0.0, text="Running...")

        def progress(count: int, total: int, result) -> None:
            bar.progress(count / total, text=f"{count} of {total}: {result.check_id}")

        try:
            results, left_out, ran = run_flow_checks(stg["engine"], checks, flow["staged"], progress)
        except Exception as exc:
            return st.error("The checks could not be run: " + old._short(exc))
        flow["check_run"] = {"results": results, "left_out": left_out, "ran": ran}
        flow["first_run"] = list(results)
        flow["fix_run"] = None
        old._forget_from(flow, "checks")
        st.rerun()
    if run is None:
        return
    names = check_names(run["ran"])
    results = run["results"]
    failed = sum(r.status == "fail" for r in results)
    st.write(f"**{sum(r.status == 'pass' for r in results)} passed, {failed} failed, "
             f"{sum(r.status == 'error' for r in results)} could not run.**")
    st.dataframe(result_rows(results, names), hide_index=True)
    if run["left_out"]:
        st.caption(f"{len(run['left_out'])} checks were not run on the copy: " +
                   "; ".join(f"{names.get(c, c)} ({why})" for c, why in run["left_out"]))
    go_on(flow, "4 Checks", True)


# ---- 5. fixes --------------------------------------------------------------------------------------------

def fixes_step(flow: dict, go_on) -> None:
    st.subheader("5. Fix what failed")
    run = flow["check_run"]
    if run is None:
        return st.info("Run the checks first (step 4).")
    names = check_names(run["ran"])
    results = run["results"]
    if flow.get("fix_run"):
        st.write("**What the fixes did**")
        st.dataframe(outcome_rows(flow.get("first_run") or results, results, names), hide_index=True)
    if not any(r.status == "fail" for r in results):
        st.success("No check fails now. Nothing is left to fix.")
        return go_on(flow, "5 Fixes", True)
    stg = flow["stg"]
    engine, ran = stg["engine"], run["ran"]
    chosen = {f.check: f for f in flow.setdefault("fixes", [])}
    suggestions = fix_suggestions(engine, ran, results, flow["small"], flow["staged"], list(chosen.values()))
    if not suggestions:
        st.caption("No fix is suggested for this kind of database. Fix the rows in the source system, and copy again.")
        return go_on(flow, "5 Fixes", True)
    st.write("A fix changes **the copy in staging only**, never the source. The gentlest fix is already chosen for every "
             "check that has one; choose *Leave as is* for the ones you want to keep. Nothing is changed until you press the "
             "button at the bottom.")
    by_id = {r.check_id: r for r in results}
    previews = run.setdefault("previews", {})
    picked = []
    for s in suggestions:
        with st.container(border=True):
            left, right = st.columns([3, 2])
            left.markdown(f"**{names.get(s.check_id, s.check_id)}**  \n{s.table}: {s.failed_rows:,} rows fail")
            for note in s.notes:
                left.caption(note)
            result = by_id.get(s.check_id)
            if result is not None and result.sample_rows:
                with left.expander("Look at some of the failing rows"):
                    columns, rows = masked_sample(result, default_policy())
                    st.dataframe(pd.DataFrame(rows, columns=columns), hide_index=True)
            options = [o for o in s.options if o.key != "review" and (o.statement or o.needs_value)]
            if not options:
                right.caption("No automatic fix for this check: fix these rows in the source, and copy again.")
                continue
            titles = {o.key: o.title for o in options}
            start = suggested_fix(s)
            before = chosen.get(s.check_id)
            key = old._init(f"gd_fix_{s.check_id}", before.option if before and before.option in titles else start)
            option_key = right.selectbox(
                "Fix", [""] + list(titles), key=key, label_visibility="collapsed",
                format_func=lambda k, t=titles, first=start: "Leave as is" if not k else t[k] + (" (suggested)" if k == first else ""))
            if not option_key:
                continue
            option = s.option(option_key)
            value = None
            if option.needs_value:
                begin = before.value if before and before.option == option_key and before.value is not None else option.value
                value_key = f"gd_fixvalue_{s.check_id}_{option_key}"
                if option.choices:
                    value = right.selectbox("Value to use", option.choices, key=old._init(
                        value_key, begin if begin in option.choices else option.choices[0]))
                else:
                    value = (right.text_input("Value to use", key=old._init(value_key, "" if begin is None else str(begin)))
                             .strip() or None)
                if value is None:
                    right.warning("Type the value to use, or leave these rows as they are.")
                    continue
            choice = FixChoice(s.check_id, option_key, value)
            if (s.check_id, option_key, value) not in previews:
                previews[(s.check_id, option_key, value)] = preview_fix(engine, ran, results, choice, flow["small"], flow["staged"])
            changes, why = previews[(s.check_id, option_key, value)]
            right.caption((f"Would change {changes:,} rows. " if changes is not None else f"Cannot be previewed: {why}. ")
                          + f"{option.explanation} Risk: {option.risk}.")
            picked.append(choice)
    word = "fix" if len(picked) == 1 else "fixes"
    if st.button(f"Make {len(picked)} {word} and check again" if picked else "Make the fixes and check again", type="primary",
                 key="gd_fix_apply", disabled=not picked):
        bar = st.progress(0.0, text="Fixing...")

        def progress(count: int, total: int, result) -> None:
            bar.progress(count / total, text=f"Checking again, {count} of {total}: {result.check_id}")

        checks = selected_checks(flow["suggestions"], flow["ticked"], flow["manual"])
        try:
            again, left_out, ran_again, fix_rows = fix_and_recheck(
                engine, checks, flow["staged"], (results, run["left_out"], ran), picked, flow["small"], progress)
        except Exception as exc:
            return st.error("The fixes could not be made: " + old._short(exc))
        made = {r["check"] for r in fix_rows if r["status"] == "fixed"}
        again_ids = {c.check for c in picked}
        flow["fixes"] = [f for f in flow["fixes"] if f.check not in again_ids] + [c for c in picked if c.check in made]
        flow["check_run"] = {"results": again, "left_out": left_out, "ran": ran_again}
        flow["fix_run"] = fix_rows
        old._forget_from(flow, "checks")
        st.rerun()
    go_on(flow, "5 Fixes", True)
