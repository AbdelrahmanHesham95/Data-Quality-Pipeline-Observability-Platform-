"""Step 6 of the second guided page (src/ui/page_guided.py): move the checked data into the warehouse.

One screen, top to bottom: where the data goes (the staging database or another one), the name of the new schema, what
moves (only the clean rows, or all of them), one list in which you name each table and each column of the warehouse,
the dry run (what would happen to every table), and one button. The extra settings (which checks reject a row, the
safety limit, the names of the reject and log schemas) are in one box that is closed until you want it.
"""
from __future__ import annotations

import pandas as pd
import streamlit as st

from src.flow.connections import connect, presets
from src.flow.dialects import SCHEMA_WORD, SchemaError, dba_script, ensure_schema, explain, kind_of
from src.flow.guided import grid_key
from src.flow.guided_move import apply_naming, naming_rows, plan_rows
from src.flow.transform_pick import transforms_yaml
from src.staging.mover import SCOPES, move_result_rows, move_tables, plan_move, verify_move
from src.ui import page_flow as old
from src.ui.logic import selected_checks

SEVERITIES = ["error", "warning", "info"]
COLUMNS = ["id", "table", "column", "new name", "move"]


def move_step(flow: dict, go_on) -> None:
    st.subheader("6. Move the data into the warehouse")
    if not flow["staged"]:
        return st.info("Copy the tables into staging first (step 3).")
    stg = flow["stg"]
    names = _table_names(flow)
    same = st.radio("Where does the data go?", [True, False], key=old._init("fl_wh_same", True), horizontal=True,
                    label_visibility="collapsed",
                    format_func=lambda v: "The staging database (new schemas)" if v else "Another database")
    wh_engine, wh_conn = stg["engine"], stg["conn"]
    if not same:
        connection, spec = old._connection_form("wh", presets(for_target=True), "DQ_WAREHOUSE_PASSWORD")
        old._show_note(connection)
        if st.button("Connect to the warehouse", key="gd_wh_connect", disabled=connection is None):
            with st.spinner("Connecting..."):
                engine, why = connect(connection)
            if engine is None:
                st.error(why)
            else:
                flow["wh"] = {"conn": connection, "engine": engine, "spec": spec}
                flow["move_plan"] = flow["move_done"] = None
                st.rerun()
        if not flow["wh"]:
            return st.caption("Connect to the warehouse to go on.")
        wh_engine, wh_conn = flow["wh"]["engine"], flow["wh"]["conn"]
        st.success(f"Connected: {wh_conn.label}")
    word = SCHEMA_WORD[wh_conn.kind]
    clean = st.text_input(f"Name of the new {word} for the clean data", key=old._init("fl_schema_clean", "curated"))
    scope = st.radio("What moves", list(SCOPES), key=old._init("fl_scope", "clean"), format_func=lambda k: SCOPES[k])
    with st.expander("More settings (which checks reject a row, the safety limit, the other schemas)"):
        a, b, c = st.columns(3)
        reject = a.text_input("Rejected rows go to", key=old._init("fl_schema_reject", "curated_reject"))
        log = b.text_input("Load log goes to", key=old._init("fl_schema_log", "dq_load"))
        max_pct = c.number_input("Do not move a table when more than this share is rejected (%)", min_value=0.0,
                                 max_value=100.0, step=5.0, key=old._init("fl_max_pct", 50.0))
        severities = st.multiselect("Checks of these severities reject a row", SEVERITIES,
                                    key=old._init("fl_severities", ["error", "warning"]))
        d, e = st.columns(2)
        cascade = d.checkbox("Reject a row whose parent row is rejected", key=old._init("fl_cascade", True))
        rejects = e.checkbox("Keep the rejected rows in their own tables", key=old._init("fl_rejects", True))
    _naming(flow, names)
    move_settings = {"scope": scope, "severities": list(severities), "max_reject_pct": float(max_pct),
                     "cascade": bool(cascade), "copy_rejects": bool(rejects), "tables": dict(names)}
    job = old._build_job(flow, {"name": st.session_state.get("fl_job_name", "my_job"), "same": same,
                                "schemas": {"clean": clean.strip(), "reject": reject.strip(), "log": log.strip()},
                                "move": move_settings})
    options = job.move_options()
    wrong = list(options.problems())
    if same and flow["copied"] and flow["copied"]["options"].stage_schema in (clean, reject, log):
        wrong.append("The staging schema and the new schemas must have different names when they are in one database.")
    for why in wrong:
        st.error(why)
    if wrong:
        return
    checks = selected_checks(flow["suggestions"] or [], flow["ticked"], flow["manual"])
    transforms = {n: t for n, t in flow["transforms"].items() if not t.empty}
    signature = (options.signature(), tuple(sorted(flow["staged"])), transforms_yaml(transforms), tuple(c.id for c in checks),
                 wh_conn.label)
    shown = flow["move_plan"]
    if shown is None or shown["sig"] != signature:
        try:
            with st.spinner("Working out what would move..."):
                shown = flow["move_plan"] = {"sig": signature, "plan": plan_move(stg["engine"], checks, flow["staged"], options)}
        except Exception as exc:
            flow["move_plan"] = None
            return st.error("The preview could not be made: " + old._short(exc))
    st.write("**What will happen**  (nothing is written yet)")
    st.dataframe(plan_rows(shown["plan"], options), hide_index=True)
    for check_id, why in shown["plan"].left_out:
        if why.startswith("custom SQL"):
            why = "a SQL check is run and reported on the staging copy, and it never rejects single rows"
        st.caption(f"Left out: {check_id} ({why})")
    done = flow["move_done"]
    again = done is not None
    if st.button("Move the data again" if again else "Move the data", type="secondary" if again else "primary", key="gd_move"):
        _move(flow, shown["plan"], options, transforms, wh_engine, wh_conn, stg)
        if flow["move_done"] is not done:
            st.rerun()
    if done is not None:
        results, proof = done["results"], done["proof"]
        st.dataframe(move_result_rows(results), hide_index=True)
        st.dataframe(proof, hide_index=True)
        if all(r.status == "loaded" and r.verified for r in results) and not any(p["status"] == "fail" for p in proof):
            st.success(f"{sum(r.loaded_rows for r in results):,} rows are in {done['label']}, in the schemas "
                       f"{options.clean_schema} and {options.reject_schema}. The proof checks passed.")
        else:
            st.warning("Something did not go through. Read the notes above.")
    st.divider()
    old._save_job(flow, job)
    go_on(flow, "6 Move", done is not None, "Press Move the data. Step 7 shows what the whole run did.")


def _table_names(flow: dict) -> dict:
    """The names chosen for the tables, kept in the flow. A job that was opened brings its own, once."""
    job = flow.get("job_loaded")
    if job is not None and flow.get("names_job") is not job:
        flow["table_names"] = dict((job.move or {}).get("tables") or {})
        flow["names_job"] = job
    names = flow.setdefault("table_names", {})
    for gone in [t for t in names if t not in flow["staged"]]:
        del names[gone]
    return names


def _naming(flow: dict, names: dict) -> None:
    small = flow["small"] or flow["sel"].narrow(flow["meta"])
    st.write("**Names in the warehouse**")
    st.caption("The first line of each table is the name of the table, the lines below are its columns. Change a name "
               "to what the warehouse should call it. Untick *Move* to leave a column out (a key column always moves).")
    tables = st.multiselect("Show only", sorted(flow["staged"]), key="gd_name_tables", placeholder="All tables")
    rows = naming_rows(small, flow["staged"], names, flow["transforms"], tables)
    grid = pd.DataFrame(rows, columns=COLUMNS).set_index("id")
    edited = st.data_editor(
        grid, key=grid_key("gd_names", flow["version"], [r["id"] for r in rows]), hide_index=True,
        disabled=["table", "column"],
        column_config={"table": st.column_config.TextColumn("Source table"),
                       "column": st.column_config.TextColumn("Source column"),
                       "new name": st.column_config.TextColumn("Name in the warehouse", width="large", required=True),
                       "move": st.column_config.CheckboxColumn("Move", width="small")})
    before = (dict(names), {t: (dict(x.rename), list(x.drop)) for t, x in flow["transforms"].items()})
    for why in apply_naming(edited.reset_index().to_dict("records"), small, flow["staged"], names, flow["transforms"]):
        st.error(why)
    after = (dict(names), {t: (dict(x.rename), list(x.drop)) for t, x in flow["transforms"].items()})
    if after != before:
        flow["move_plan"] = flow["move_done"] = None


def _move(flow, plan, options, transforms, wh_engine, wh_conn, stg) -> None:
    for schema in (options.clean_schema, options.reject_schema, options.log_schema):
        try:
            ensure_schema(wh_engine, schema, wh_conn.user)
        except SchemaError as exc:
            st.error(str(exc))
            if wh_conn.kind in ("oracle", "teradata"):
                st.code(dba_script(wh_conn.kind, [schema], wh_conn.user), language="sql")
            return
    bar = st.progress(0.0, text="Starting...")

    def progress(done: int, total: int, note: str) -> None:
        bar.progress(done / total, text=f"{done} of {total}: {note}")

    try:
        results, made = move_tables(stg["engine"], wh_engine, plan, options, transforms, flow["src"]["conn"].label, progress)
        proof = verify_move(wh_engine, plan, results, options, made)
        flow["move_done"] = {"results": results, "proof": proof, "label": wh_conn.label, "options": options,
                             "engine": wh_engine}
    except Exception as exc:
        st.error("Nothing was moved. " + explain(exc, kind_of(wh_engine)))
    bar.progress(1.0, text="Finished.")
