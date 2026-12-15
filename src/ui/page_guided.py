"""The second guided page: seven steps, one question each.

    1 Scan   2 Where to   3 What   4 Checks   5 Fixes   6 Move   7 Results

Scan the source, say where the staging copy goes (the same database or another one), choose what to copy and copy it,
run the checks, fix what failed, move the clean data into the warehouse under the names you choose, and read what the
run did. The state is the same as the older guided page (st.session_state["fl"]), so both pages can be used on the same
work. Steps 4 to 7 are in src/ui/guided_checks.py, guided_move.py and guided_results.py. The rules are in
src/flow/guided*.py, the engine in src/flow/.
"""
from __future__ import annotations

from datetime import date

import pandas as pd
import streamlit as st

from src.flow.catalog import catalog_rows, scan_catalog
from src.flow.connections import connect, presets
from src.flow.copy import copy_tables, plan_copy
from src.flow.dialects import SCHEMA_WORD, dba_script, explain, kind_of, write_test
from src.flow.filters import build_where, describe, new_filter, operators_for, values_needed
from src.flow.filters import kind_of as column_kind
from src.flow.guided import HIDE_CHOICES, all_suggested_hidden, apply_grid, column_grid, copy_signature, grid_key, \
    hide_suggested, set_picked
from src.flow.same_db import same_database_problems
from src.flow.selection import find_tables, sensitive_columns, validate_where
from src.results.masking import default_policy
from src.staging.stage import StageOptions, stage_plan_rows, stage_result_rows, staged_tables
from src.ui import guided_checks, guided_move, guided_results, page_flow as old

STEPS = ["1 Scan", "2 Where to", "3 What", "4 Checks", "5 Fixes", "6 Move", "7 Results"]


def render() -> None:
    st.title("Guided flow")
    flow = old._flow()
    old._keep_form_values()
    if flow.get("goto"):
        st.session_state["gd_step"] = flow.pop("goto")
    st.radio("Step", STEPS, horizontal=True, key="gd_step", label_visibility="collapsed")
    step = st.session_state.get("gd_step", STEPS[0])
    pages = {"1 Scan": _scan, "2 Where to": _where, "3 What": _what,
             "4 Checks": lambda f: guided_checks.checks_step(f, _continue),
             "5 Fixes": lambda f: guided_checks.fixes_step(f, _continue),
             "6 Move": lambda f: guided_move.move_step(f, _continue),
             "7 Results": guided_results.results_step}
    pages[step](flow)


def _continue(flow: dict, step: str, ready: bool, why: str = "") -> None:
    """The one button of a step that moves on. It stays grey until the step is done."""
    if not ready:
        if why:
            st.caption(why)
        return
    nxt = STEPS[STEPS.index(step) + 1]
    if st.button(f"Continue to {nxt[2:].lower()}", type="primary", key=f"gd_continue_{step[0]}"):
        flow["goto"] = nxt
        st.rerun()


# ---- 1. scan ---------------------------------------------------------------------------------------------

def _scan(flow: dict) -> None:
    st.subheader("1. Scan the database")
    st.write("Connect to the database you copy from. The tool only **reads** it, so use a login that cannot change anything.")
    old._open_job(flow)
    connection, spec = old._connection_form("src", presets(), "DQ_SOURCE_PASSWORD")
    old._show_note(connection)
    if st.button("Connect and scan", type="primary", key="gd_scan", disabled=connection is None or not connection.host.strip()):
        with st.spinner("Connecting..."):
            engine, why = connect(connection)
        if engine is None:
            st.error(why)
        else:
            try:
                with st.spinner("Reading schemas, tables, columns, keys and relations..."):
                    meta = scan_catalog(engine, connection.database or connection.host)
            except Exception as exc:
                st.error(explain(exc, kind_of(engine), connection.password))
            else:
                old._forget_from(flow, "source")
                flow.update(src={"conn": connection, "engine": engine, "spec": spec}, meta=meta)
                flow.pop("job_loaded", None)
                flow["version"] += 1
                st.rerun()
    meta = flow["meta"]
    if meta is None:
        return
    tables = [t for t in meta.tables if t.kind == "table"]
    st.success(f"{flow['src']['conn'].label}: {len(tables)} tables and {len(meta.tables) - len(tables)} views in "
               f"{len(meta.schemas)} schemas, {sum(len(t.columns) for t in meta.tables)} columns, "
               f"{len(meta.relationships)} relations.")
    st.dataframe(catalog_rows(meta), hide_index=True)
    _continue(flow, "1 Scan", True)


# ---- 2. where to -----------------------------------------------------------------------------------------

def _where(flow: dict) -> None:
    st.subheader("2. Where should the copy go?")
    meta = flow["meta"]
    if meta is None:
        return st.info("Scan the database first (step 1).")
    st.write("The checks run on a copy of the tables you choose, so the source is not read again. The copy goes into a "
             "schema of its own, in the same database or in another one.")
    same = st.radio("Where does the copy go?", [False, True], key=old._init("fl_stg_same", False), horizontal=True,
                    label_visibility="collapsed",
                    format_func=lambda v: "The same database (a new schema)" if v else "Another database")
    if flow["stg"] and bool(flow["stg"].get("same")) != bool(same):
        flow["stg"] = None
        old._forget_from(flow, "selection")
    if same:
        connection, spec = old._same_database_form(flow["src"])
    else:
        connection, spec = old._connection_form("stg", presets(for_target=True), "DQ_STAGING_PASSWORD")
    old._show_note(connection)
    word = SCHEMA_WORD[connection.kind] if connection is not None else "schema"
    default = "stg_" + old._safe_schema(flow["src"]["conn"].database or flow["src"]["conn"].host)
    schema = st.text_input(f"Name of the new {word} for the copy", key=old._init("fl_schema_staging", default),
                           help="Put the source in the name (stg_sqlserver, stg_oracle) so two sources never share a staging area.")
    options = StageOptions(stage_schema=schema.strip())
    wrong = list(options.problems())
    careful: list[str] = []
    if connection is not None:
        more, careful = same_database_problems(flow["src"]["conn"], connection, options.stage_schema, meta)
        wrong += more
    for why in wrong:
        st.error(why)
    for why in careful:
        st.warning(why)
    if st.button("Connect and test", type="primary", key="gd_stg", disabled=connection is None or bool(wrong)):
        with st.spinner("Connecting and writing a test table..."):
            engine, why = connect(connection)
            ok, reason = (False, why) if engine is None else write_test(engine, options.stage_schema, connection.user)
        if engine is None or not ok:
            flow["stg"] = None
            st.error(reason)
            if engine is not None and connection.kind in ("oracle", "teradata"):
                st.code(dba_script(connection.kind, [options.stage_schema], connection.user), language="sql")
        else:
            old._forget_from(flow, "selection")
            flow["stg"] = {"conn": connection, "engine": engine, "spec": spec, "same": bool(same),
                           "schema": options.stage_schema}
            st.rerun()
    stg = flow["stg"]
    if stg:
        st.success(f"Ready: {stg['conn'].label}, {SCHEMA_WORD[stg['conn'].kind]} {stg['schema']}. A table was created, "
                   "filled and dropped there.")
        if stg["conn"].host.lower().endswith((".windows.net", ".amazonaws.com", ".azure.com")):
            st.warning("This database is in the cloud: the rows you copy leave this computer.")
    _continue(flow, "2 Where to", bool(stg) and stg["schema"] == options.stage_schema,
              "Press Connect and test. The next step opens when the login can write there.")


# ---- 3. what ---------------------------------------------------------------------------------------------

def _what(flow: dict) -> None:
    st.subheader("3. What do you want to copy?")
    meta, sel, stg = flow["meta"], flow["sel"], flow["stg"]
    if meta is None or not stg:
        return st.info("Scan the database and say where the copy goes first (steps 1 and 2).")
    left, right = st.columns([1, 2])
    schemas = left.multiselect("Schema", sorted({t.schema for t in meta.tables}), key="gd_schemas", placeholder="All schemas")
    words = right.text_input("Table name contains", key="gd_words", placeholder="for example account")
    shown = find_tables(meta, words, schemas, ["table", "view"])
    names = [t.full_name for t in shown]
    everything = bool(names) and all(n in sel.picks for n in names)
    if st.checkbox(f"Select all {len(names)} shown tables", value=everything, disabled=not names) != everything:
        set_picked(sel, sorted(set(sel.picks) - set(names)) if everything else sorted(set(sel.picks) | set(names)))
        old._forget_from(flow, "selection")
        flow["version"] += 1
        st.rerun()

    grid = pd.DataFrame([{"copy": n in sel.picks, "table": t.full_name, "kind": t.kind, "columns": len(t.columns),
                          "rows": t.row_count} for n, t in zip(names, shown)],
                        columns=["copy", "table", "kind", "columns", "rows"])
    edited = st.data_editor(grid, hide_index=True, key=grid_key("gd_tables", flow["version"], names),
                            disabled=["table", "kind", "columns", "rows"],
                            column_config={"copy": st.column_config.CheckboxColumn("Copy", width="small")})
    wanted = {r["table"] for r in edited.to_dict("records") if r["copy"]}
    keep = [n for n in sel.picks if n not in names] + [n for n in names if n in wanted]
    if set(keep) != set(sel.picks):
        set_picked(sel, keep)
        old._forget_from(flow, "selection")
        st.rerun()
    if not sel.picks:
        return st.info("Tick the tables you want in the first column.")

    _columns(flow)
    problems = sel.problems(meta)
    for why in problems:
        st.error(why)
    if not problems:
        _copy(flow)


def _columns(flow: dict) -> None:
    meta, sel = flow["meta"], flow["sel"]
    focus = st.selectbox("Columns of", list(sel.picks), key="gd_focus",
                         help="Untick a column to leave it out. Hide a sensitive one: the column is copied, its values are not.")
    table, pick = meta.table(focus), sel.picks[focus]
    chosen = set(pick.chosen(table))
    suggested = [c for c in sensitive_columns(table) if c in chosen]
    if suggested:
        every = all_suggested_hidden(table, pick)
        if st.checkbox(f"Hide the {len(suggested)} columns that look sensitive ({', '.join(suggested)})",
                       value=every, key=f"gd_hide_all_{focus}_{every}") != every:
            hide_suggested(table, pick, not every)
            old._forget_from(flow, "selection")
            st.rerun()
    rows = pd.DataFrame(column_grid(table, pick), columns=["copy", "column", "type", "key", "hide", "looks sensitive"])
    edited = st.data_editor(rows, hide_index=True, key=f"gd_cols_{focus}_{flow['version']}",
                            disabled=["column", "type", "key", "looks sensitive"],
                            column_config={"copy": st.column_config.CheckboxColumn("Copy", width="small"),
                                           "hide": st.column_config.SelectboxColumn("Hide values", options=HIDE_CHOICES)})
    before = (pick.columns, dict(pick.hide))
    apply_grid(table, pick, edited.to_dict("records"))
    if (pick.columns, pick.hide) != before:
        old._forget_from(flow, "selection")
    with st.expander("Only some rows (optional)", expanded=bool(pick.filters or pick.where or pick.row_limit)):
        _rows(flow, table, pick, focus)


def _rows(flow: dict, table, pick, focus: str) -> None:
    """Only some rows: pick a column, a condition and a value, press Add filter. The filters are joined with AND."""
    version = flow["version"]
    dialect = flow["src"]["engine"].dialect
    quote, name = dialect.identifier_preparer.quote, dialect.name
    by_hand = st.toggle("Write the condition myself (advanced)",
                        key=old._init(f"gd_adv_{focus}_{version}", bool(pick.where and not pick.filters)))
    if by_hand:
        pick.filters = []
        pick.where = st.text_input("Only the rows where", key=old._init(f"gd_where_{focus}_{version}", pick.where),
                                   placeholder="for example  status = 'ACTIVE'")
    else:
        _filter_builder(version, table, pick, focus, quote, name)
    pick.row_limit = int(st.number_input("First N rows (0 = all)", min_value=0, step=1000,
                                         key=old._init(f"gd_limit_{focus}_{version}", int(pick.row_limit))))


def _filter_builder(version: int, table, pick, focus: str, quote, dialect: str) -> None:
    for i, f in enumerate(list(pick.filters)):
        left, right = st.columns([6, 1])
        left.write(f"{i + 1}. only the rows where **{describe(f)}**")
        if right.button("Remove", key=f"gd_fdel_{focus}_{i}_{version}"):
            del pick.filters[i]
            st.rerun()
    types = {c.name: c.generic_type for c in table.columns}
    seq = st.session_state.setdefault("gd_fseq", 0)
    a, b, c = st.columns([2, 2, 3])
    column = a.selectbox("Column", list(types), key=f"gd_fcol_{focus}_{version}",
                         format_func=lambda n: f"{n}  ({types[n] or 'unknown'})")
    op = b.selectbox("Condition", operators_for(types[column]), key=f"gd_fop_{focus}_{column}_{version}")
    need, key = values_needed(op), f"gd_fval_{focus}_{column}_{op}_{seq}_{version}"
    value = value2 = ""
    if need:
        if column_kind(types[column]) == "date":
            value = c.date_input("Date" if need == 1 else "From", value=date.today(), key=key).isoformat()
            if need == 2:
                value2 = c.date_input("To", value=date.today(), key=key + "b").isoformat()
        else:
            value = c.text_input("Values, separated by commas" if need == "many" else "Value", key=key)
            if need == 2:
                value2 = c.text_input("and", key=key + "b")
    if st.button("Add filter", key=f"gd_fadd_{focus}_{version}"):
        new = new_filter(column, op, value, value2)
        try:
            why = validate_where(build_where(pick.filters + [new], table, quote, dialect))
        except ValueError as exc:
            why = [str(exc)]
        if why:
            st.error(why[0])
        else:
            pick.filters.append(new)
            st.session_state["gd_fseq"] = seq + 1
            st.rerun()
    if pick.filters:
        st.caption("All the filters must be true for a row to be copied. Upper and lower case may count as different "
                   "letters, it depends on the database.")
    try:
        pick.where = build_where(pick.filters, table, quote, dialect)
    except ValueError:
        pick.where = "1 = 0"            # a filter that cannot be built copies nothing, never everything; the page says why


def _copy(flow: dict) -> None:
    meta, sel, stg = flow["meta"], flow["sel"], flow["stg"]
    options = StageOptions(stage_schema=stg["schema"])
    signature = copy_signature(sel, options.stage_schema, stg["conn"].label)
    plan = flow["plans"]
    if plan is None or plan["sig"] != signature:
        try:
            with st.spinner("Counting the rows to copy..."):
                plan = flow["plans"] = {"sig": signature, "rows": plan_copy(flow["src"]["engine"], sel, meta, options)}
        except Exception as exc:
            return st.error("The copy cannot be planned: " + old._short(exc))
    plans = plan["rows"]
    st.dataframe(stage_plan_rows(plans), hide_index=True)
    st.caption(f"{sum(p.stageable for p in plans)} tables, {sum(p.rows for p in plans if p.stageable):,} rows will be "
               f"copied into {options.stage_schema}. The copy holds the real values of every column you did not hide: "
               "treat it like the source.")
    done = flow["copied"]
    stale = done is not None and done.get("sig") != signature
    if stale:
        st.info("You changed the choice after the last copy. Copy again before you continue.")
    if st.button("Copy again" if done else "Copy to staging", type="primary" if stale or not done else "secondary",
                 key="gd_copy", disabled=not any(p.stageable for p in plans)):
        bar = st.progress(0.0, text="Starting...")

        def progress(count: int, total: int, note: str) -> None:
            bar.progress(count / total, text=f"{count} of {total}: {note}")

        try:
            policy = default_policy() if any(p.hide for p in sel.picks.values()) else None
            results = copy_tables(flow["src"]["engine"], stg["engine"], plans, sel, options, flow["src"]["conn"].label,
                                  policy, stg["conn"].user, progress)
            staged = {k: v for k, v in staged_tables(stg["engine"], options).items() if k in sel.picks}
            old._forget_from(flow, "copy")
            flow["copied"] = {"results": results, "options": options, "label": stg["conn"].label, "sig": signature}
            flow["staged"] = staged
        except Exception as exc:
            return st.error("Nothing was copied. " + explain(exc, kind_of(stg["engine"])))
        st.rerun()
    if done is not None and not stale:
        results = done["results"]
        good = [r for r in results if r.status == "staged"]
        st.dataframe(stage_result_rows(results), hide_index=True)
        if good and all(r.verified for r in good):
            st.success(f"{len(good)} tables are in {done['label']}, with the same number of rows as the source.")
    _continue(flow, "3 What", bool(flow["staged"]) and not stale)
