"""Page 2: choose which checks to run: tick suggestions, or build your own."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from src.checks.definition import OPERATORS, SEVERITIES
from src.checks.suggest import suggest_checks
from src.inspector.generic_types import GENERIC_TYPES
from src.ui import state
from src.ui.logic import (BUILDER, CHECK_LABELS, LABEL_TO_TYPE, build_manual_check, checks_yaml, column_choices,
                          load_pack_text, selected_checks, selection_rows, suggestion_rows)


def render() -> None:
    st.title("2. Choose checks")
    if state.need_scan():
        return
    meta = state.get("meta")
    if state.get("suggestions") is None:
        state.put(suggestions=suggest_checks(meta), ticked={}, manual=[], ticks_version=0)

    chosen = selected_checks(state.get("suggestions"), state.get("ticked"), state.get("manual"))
    st.caption(f"{len(chosen)} checks selected so far. Nothing runs until page 3.")
    tab_suggest, tab_build, tab_mine = st.tabs(["Suggested checks", "Build your own", "Your selection"])
    with tab_suggest:
        _suggested_tab(meta)
    with tab_build:
        _build_tab(meta)
    with tab_mine:
        _selection_tab()


# ---- tab 1 ---------------------------------------------------------------------

def _suggested_tab(meta) -> None:
    suggestions, ticked = state.get("suggestions"), state.get("ticked")
    if not suggestions:
        st.info("Nothing to suggest for this database. Use **Build your own**.")
        return
    st.write("The tool looked at the structure, the relations, the data and the column names. "
             "Each row says **why** it was suggested. Untick what you do not want.")
    f1, f2, f3 = st.columns(3)
    tables = f1.multiselect("Only these tables", sorted({s.check.table for s in suggestions}))
    kinds = f2.multiselect("Only these kinds of check", sorted({CHECK_LABELS[s.check.type] for s in suggestions}))
    basis = f3.multiselect("Only this evidence", sorted({s.basis for s in suggestions}),
                           help="structure, relationship, profile (the data) or name (the column name)")
    shown = [s for s in suggestions
             if (not tables or s.check.table in tables) and (not kinds or CHECK_LABELS[s.check.type] in kinds)
             and (not basis or s.basis in basis)]

    b1, b2, _ = st.columns([1, 1, 4])
    if b1.button("Tick all shown"):
        ticked.update({s.check.id: True for s in shown})
        state.put(ticks_version=state.get("ticks_version", 0) + 1)
        st.rerun()
    if b2.button("Untick all shown"):
        ticked.update({s.check.id: False for s in shown})
        state.put(ticks_version=state.get("ticks_version", 0) + 1)
        st.rerun()

    frame = pd.DataFrame(suggestion_rows(shown, ticked))
    if frame.empty:
        st.info("No suggestion matches these filters.")
        return
    edited = st.data_editor(
        frame, hide_index=True, key=f"suggest_editor_{state.get('ticks_version', 0)}",
        disabled=[c for c in frame.columns if c != "use"],
        column_config={"use": st.column_config.CheckboxColumn("Use"),
                       "why": st.column_config.TextColumn("Why", width="large"),
                       "id": None})                       # kept as data, not shown
    for _, row in edited.iterrows():
        ticked[row["id"]] = bool(row["use"])


# ---- tab 2 ---------------------------------------------------------------------

def _build_tab(meta) -> None:
    st.write("Pick a table, the columns, and what must be true. The tool shows only what that kind of check needs.")
    kind_label = st.selectbox("What do you want to check?", list(LABEL_TO_TYPE), key="b_kind")
    kind = LABEL_TO_TYPE[kind_label]
    spec = BUILDER[kind]

    table_name, columns, numeric = "", [], False
    if spec["columns"] != "none":
        tables = sorted(t.full_name for t in meta.tables)
        table_name = st.selectbox("Table", tables, key="b_table")
        table = meta.table(table_name)
        labels = column_choices(table)
        if spec["columns"] == "one":
            pick = st.selectbox("Column", list(labels), format_func=labels.get, key=f"b_col_{table_name}")
            columns = [pick] if pick else []
        elif spec["columns"] == "two":
            first = st.selectbox("First column", list(labels), format_func=labels.get, key=f"b_c1_{table_name}")
            second = st.selectbox("Second column", list(labels), format_func=labels.get, index=min(1, len(labels) - 1),
                                  key=f"b_c2_{table_name}")
            columns = [first, second]
        else:
            columns = st.multiselect("Columns", list(labels), format_func=labels.get, key=f"b_cols_{table_name}")
        numeric = bool(columns) and all(c.generic_type in ("integer", "decimal")
                                        for c in table.columns if c.name in columns)
    elif kind == "row_count":
        table_name = st.selectbox("Table", sorted(t.full_name for t in meta.tables), key="b_table_rc")
    elif kind == "custom_sql":
        table_name = st.selectbox("Table this check is about (optional)", ["(none)"] + sorted(t.full_name for t in meta.tables))
        table_name = "" if table_name == "(none)" else table_name

    raw = {}
    for name, label, input_kind, hint in spec["params"]:
        key = f"b_{kind}_{name}"
        if input_kind == "table":
            raw[name] = st.selectbox(label, sorted(t.full_name for t in meta.tables), key=key)
        elif input_kind == "ref_column":
            other = meta.table(raw.get("ref_table", ""))
            raw[name] = st.selectbox(label, [c.name for c in other.columns] if other else [], key=f"{key}_{raw.get('ref_table')}")
        elif input_kind == "operator":
            raw[name] = st.selectbox(label, list(OPERATORS), index=OPERATORS.index(">="), help=hint, key=key)
        elif input_kind == "types":
            raw[name] = st.multiselect(label, [t for t in GENERIC_TYPES if t != "unknown"], help=hint, key=key)
        elif input_kind == "sql":
            raw[name] = st.text_area(label, help=hint, key=key, height=120)
        else:
            raw[name] = st.text_input(label, help=hint, key=key)

    c1, c2 = st.columns(2)
    severity = c1.selectbox("How serious is a failure?", list(SEVERITIES), index=1, key="b_sev")
    threshold = c2.number_input("Failing rows allowed (%)", min_value=0.0, max_value=100.0, value=0.0, step=0.5,
                                help="0 means any failing row fails the check.", key="b_thr")
    description = st.text_input("Describe it in your own words (optional)", key="b_desc")

    if st.button("Add this check", type="primary"):
        manual = state.get("manual")
        taken = {s.check.id for s in state.get("suggestions")} | {c.id for c in manual}
        check, problems = build_manual_check(kind, table_name, columns, raw, severity, threshold,
                                             description, taken, numeric=numeric)
        if problems:
            st.error("Not added: " + "; ".join(problems) + ".")
        else:
            manual.append(check)
            st.success(f"Added: {check.description}")
            st.rerun()


# ---- tab 3 ---------------------------------------------------------------------

def _selection_tab() -> None:
    suggestions, ticked, manual = state.get("suggestions"), state.get("ticked"), state.get("manual")
    chosen = selected_checks(suggestions, ticked, manual)
    if not chosen:
        st.warning("No check is selected. Tick suggestions or build your own.")
    else:
        st.dataframe(selection_rows(chosen, manual), hide_index=True)
    if manual:
        remove = st.multiselect("Remove checks you built", [c.id for c in manual])
        if remove and st.button("Remove"):
            state.put(manual=[c for c in manual if c.id not in remove])
            st.rerun()
    st.download_button("Download this selection as a YAML check pack",
                       checks_yaml(suggestions, ticked, manual), file_name="my_checks.yml",
                       mime="text/yaml", disabled=not chosen,
                       help="A check pack is a plain text file. Phase 6 will let you save and reload selections.")
    upload = st.file_uploader("Add checks from a YAML check pack", type=["yml", "yaml"])
    if upload is not None and st.button("Add the checks from this file"):
        try:
            loaded = load_pack_text(upload.getvalue().decode("utf-8"))
        except Exception as exc:        # a bad file is reported, never a crash
            st.error(f"That file was not accepted: {exc}")
        else:
            taken = {s.check.id for s in suggestions} | {c.id for c in manual}
            for check in loaded:
                if check.id in taken:
                    check.id = f"{check.id}_file"
                manual.append(check)
                taken.add(check.id)
            st.success(f"Added {len(loaded)} checks from the file.")
            st.rerun()
    if chosen:
        st.info("Next: open **3. Run** in the sidebar.")
