"""Page 1: tell the tool which database to look at, then scan it."""
from __future__ import annotations

import streamlit as st

from src.inspector.scan import scan
from src.ui import state
from src.ui.connection import (LATER, SUPPORTED, ConnectionSettings, build_engine, environment_available,
                               friendly_error, settings_from_environment, test_connection)
from src.ui.logic import columns_overview, tables_overview


def render() -> None:
    st.title("1. Connect and scan")
    st.write("Tell the tool which database to look at. It only **reads** your data, "
             "so use a login that can read but not change anything.")

    choice = st.selectbox("Database type", [*SUPPORTED, *(f"{n} (coming in Phase 7)" for n in LATER)])
    if choice not in SUPPORTED:
        st.info("The PostgreSQL and Oracle readers are built in Phase 7. Everything after the scan "
                "already works the same way for them.")
        return

    demo = False
    if environment_available():
        demo = st.checkbox("Use this project's demo settings (BankDemo, read-only login)",
                           help="The passwords stay inside the container; they never reach the browser.")
    if demo:
        settings = settings_from_environment()
        try:
            writer = settings_from_environment(writer=True)
        except ValueError:                       # the write login is optional
            writer = None
        st.caption(f"Using {settings.label}." + (" Results can be saved inside this database "
                   "through the demo write login (dq schema only)." if writer else ""))
    else:
        left, right = st.columns(2)
        host = left.text_input("Server (host)", value="", placeholder="for example mssql or 10.0.0.5")
        port = right.number_input("Port", min_value=1, max_value=65535, value=1433)
        database = left.text_input("Database name")
        user = right.text_input("User name (read-only login)")
        password = left.text_input("Password", type="password")
        trust = right.checkbox("Trust the server certificate", value=True,
                               help="Needed for lab servers with a self-made certificate.")
        settings = ConnectionSettings(host, int(port), database, user, password, trust)
        with st.expander("Optional: a login that may save results inside this database"):
            st.caption("Leave empty if you will save results somewhere else. This login only needs "
                       "permission to create and fill tables in a schema called dq.")
            w_user = st.text_input("Results login: user name")
            w_pass = st.text_input("Results login: password", type="password")
        writer = (ConnectionSettings(host, int(port), database, w_user, w_pass, trust)
                  if w_user and w_pass else None)

    with st.expander("Scan options", expanded=False):
        profile = st.checkbox("Also profile the data (empty values, distinct values, common values)", value=True,
                              help="Reads data. Needed for the best suggestions.")
        rows = st.number_input("Profile only the first N rows of each table (0 = every row)",
                               min_value=0, value=100_000, step=10_000,
                               help="Keeps big tables fast. Random sampling arrives in Phase 7.")

    if st.button("Connect and scan", type="primary"):
        _connect(settings, writer, profile, int(rows))

    meta = state.get("meta")
    if meta is not None:
        _show_scan(meta)


def _connect(settings: ConnectionSettings, writer: ConnectionSettings | None, profile: bool, rows: int) -> None:
    problems = settings.problems()
    if problems:
        st.error("Please fix: " + "; ".join(problems) + ".")
        return
    with st.status("Connecting...", expanded=True) as status:
        engine = build_engine(settings)
        ok, why = test_connection(engine, settings.password)
        if not ok:
            status.update(label="Could not connect", state="error")
            st.error(why)
            return
        writer_engine = None
        if writer is not None:
            candidate = build_engine(writer)
            ok_w, why_w = test_connection(candidate, writer.password)
            if ok_w:
                writer_engine = candidate
            else:
                st.warning(f"The results login did not work ({why_w}). You can still save results elsewhere.")
        st.write("Connected. Reading tables, columns, keys and relations...")
        try:
            meta = scan(engine, settings.database, profile=profile, sample_rows=rows or None)
        except Exception as exc:
            status.update(label="The scan failed", state="error")
            st.error(friendly_error(exc, settings.password))
            return
        status.update(label=f"Scanned {len(meta.tables)} tables", state="complete")
    state.reset_work()
    state.put(engine=engine, writer_engine=writer_engine, label=settings.label, meta=meta)


def _show_scan(meta) -> None:
    st.success(f"Connected to **{state.get('label')}**   |   scanned {meta.scanned_at}")
    tables = [t for t in meta.tables if t.kind == "table"]
    a, b, c, d = st.columns(4)
    a.metric("Tables", len(tables))
    b.metric("Views", len(meta.tables) - len(tables))
    c.metric("Columns", sum(len(t.columns) for t in meta.tables))
    d.metric("Relations", len(meta.relationships))
    st.subheader("Tables")
    st.dataframe(tables_overview(meta), hide_index=True)
    st.subheader("Columns of one table")
    names = [t.full_name for t in sorted(meta.tables, key=lambda t: t.full_name)]
    pick = st.selectbox("Table", names)
    table = meta.table(pick)
    if table is not None:
        st.dataframe(columns_overview(table), hide_index=True)
    if meta.relationships:
        with st.expander(f"Relations between tables ({len(meta.relationships)})"):
            st.dataframe([{"from": f"{r.from_table}.{', '.join(r.from_columns)}",
                           "to": f"{r.to_table}.{', '.join(r.to_columns)}",
                           "declared": "yes" if r.declared else "inferred",
                           "confidence": round(r.confidence, 2), "why": r.evidence}
                          for r in meta.relationships], hide_index=True)
    st.info("Next: open **2. Choose checks** in the sidebar.")
