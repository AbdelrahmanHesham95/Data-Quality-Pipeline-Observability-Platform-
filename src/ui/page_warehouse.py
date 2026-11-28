"""Page 8: move the clean rows of the checked tables into a warehouse, local or in the cloud.

The page does three things, in this order:
  1. choose WHERE the rows go (the local warehouse, Azure SQL Database, or details you type) and connect
  2. choose WHAT moves (tables, which checks reject a row, replace or add) and preview it: nothing is written yet
  3. move the clean rows, then run the same row-level checks on the warehouse to prove it is clean

It uses the checks selected on page 2 and reads the source with the same read-only login as the other pages.
The rows that break a check are not moved: they go to a reject table, with the names of the checks they broke.
"""
from __future__ import annotations

import streamlit as st

from src.results.masking import default_policy
from src.ui import state
from src.ui.logic import selected_checks
from src.warehouse import targets
from src.warehouse.loader import (MODES, Options, default_tables, load_tables, plan_load, plan_rows, result_rows,
                                  row_level, verify_warehouse)

SEVERITIES = ["error", "warning", "info"]
TYPED = list(targets.TYPED_KINDS)


def render() -> None:
    st.title("8. Move clean data to a warehouse")
    if state.need_scan():
        return
    suggestions = state.get("suggestions")
    if suggestions is None:
        st.info("Choose checks first: open **2. Choose checks** in the sidebar. The checks decide which rows are clean.")
        return
    checks = selected_checks(suggestions, state.get("ticked"), state.get("manual"))
    if not checks:
        st.warning("No check is selected. Go back to **2. Choose checks**.")
        return
    reject_capable = [c for c in checks if row_level(c)]
    st.write(f"**{len(reject_capable)} of the {len(checks)} selected checks** look at single rows, so they can decide "
             f"that a row is bad. A row that breaks one of them is **not moved**; every other row is. "
             f"Source: **{state.get('label')}** (read only).")

    st.subheader("1. Where do the clean rows go?")
    target = _choose_target()

    st.subheader("2. What should move?")
    options, tables = _choose_what(state.get("meta"), checks, target)
    if options is None:
        return

    st.subheader("3. Preview")
    _preview(checks, tables, options)

    st.subheader("4. Move")
    _move(checks, options, target)


# ---- 1. the target --------------------------------------------------------------------

def _choose_target() -> "targets.Target | None":
    named = targets.available_targets()
    labels = {key: label + ("" if not missing else "  (settings missing)") for key, label, missing in named}
    choices = list(labels) + ["typed"]
    chosen = st.radio("Warehouse", choices, key="wh_choice", horizontal=False,
                      format_func=lambda k: labels.get(k, "Another database: type the connection details"))
    if chosen == "typed":
        kind = st.selectbox("Type", TYPED, key="wh_type")
        c1, c2 = st.columns([3, 1])
        host = c1.text_input("Server", key="wh_host", placeholder="myserver.database.windows.net")
        # the key holds the type, so each type starts with its own usual port
        port = c2.number_input("Port", min_value=1, max_value=65535, key=f"wh_port_{targets.TYPED_KINDS[kind]}",
                               value=targets.DEFAULT_PORT[targets.TYPED_KINDS[kind]])
        database = st.text_input("Database", key="wh_db")
        c3, c4 = st.columns(2)
        user = c3.text_input("User", key="wh_user")
        password = c4.text_input("Password", type="password", key="wh_password",
                                 help="Kept only while this browser tab is open. It is not written anywhere.")
        if st.button("Connect to the warehouse", key="wh_connect_typed"):
            _connect(lambda: targets.typed_target(kind, host, int(port), database, user, password), password)
    else:
        missing = dict((k, m) for k, _, m in named)[chosen]
        if missing:
            st.warning("These settings are missing in the container: " + ", ".join(missing) + ". "
                       + ("Add them to the .env file, then run `docker compose up -d app`."
                          if chosen == "azure" else "Run `python -m scripts.create_warehouse` after adding them."))
        if st.button("Connect to this warehouse", key="wh_connect_env", disabled=bool(missing)):
            _connect(lambda: targets.open_target(chosen), "")
    target = state.get("wh_target")
    if target is not None:
        st.success(f"Connected: {target.label}")
        if target.cloud:
            st.warning("This warehouse is in the cloud. The rows you move leave this computer. "
                       "Consider hiding the sensitive columns below.")
    return target


def _connect(opener, secret: str) -> None:
    with st.spinner("Connecting..."):
        try:
            state.put(wh_target=opener())
        except targets.TargetError as exc:
            state.put(wh_target=None)
            st.error(str(exc).replace(secret, "***") if secret else str(exc))
        except Exception as exc:                                    # a driver problem, still in words
            state.put(wh_target=None)
            st.error(targets.explain(exc, secret))


# ---- 2. what moves --------------------------------------------------------------------

def _choose_what(meta, checks, target):
    offered = sorted(t.full_name for t in meta.tables if t.kind == "table")
    default = default_tables(meta, checks)
    tables = st.multiselect("Tables to move", offered, default=default, key="wh_tables",
                            help="By default: the tables that have a selected check, and the tables those checks refer to.")
    c1, c2 = st.columns(2)
    severities = c1.multiselect("Checks of these severities reject a row", SEVERITIES, default=["error", "warning"],
                                key="wh_severities")
    max_pct = c2.number_input("Do not move a table when more than this share of its rows is rejected (%)",
                              min_value=0.0, max_value=100.0, value=50.0, step=5.0, key="wh_max_pct")
    mode = st.radio("When the table is already in the warehouse", list(MODES), format_func=MODES.get, key="wh_mode")
    c3, c4, c5 = st.columns(3)
    cascade = c3.checkbox("Also reject rows whose parent row is rejected", value=True, key="wh_cascade",
                          help="A transaction of a rejected account would point at nothing in the warehouse. "
                               "This keeps the warehouse consistent, through as many levels as there are.")
    copy_rejects = c4.checkbox("Keep the rejected rows in reject tables", value=True, key="wh_rejects",
                               help="So the people who own the data can fix them. They hold the real values.")
    hide = c5.checkbox("Hide sensitive values (fingerprints)", value=bool(target is not None and target.cloud),
                       key=f"wh_hide_{'cloud' if target is not None and target.cloud else 'local'}",
                       help="National ids, emails and phones are replaced by fingerprints in every row that is written.")
    with st.expander("Names in the warehouse"):
        d1, d2, d3 = st.columns(3)
        clean_schema = d1.text_input("Schema for the clean rows", value="clean", key="wh_s_clean")
        reject_schema = d2.text_input("Schema for the rejected rows", value="reject", key="wh_s_reject")
        log_schema = d3.text_input("Schema for the load log", value="dq_load", key="wh_s_log")
    options = Options(mode=mode, severities=tuple(severities), max_reject_pct=float(max_pct), copy_rejects=copy_rejects,
                      hide_sensitive=hide, cascade=cascade, clean_schema=clean_schema.strip(),
                      reject_schema=reject_schema.strip(), log_schema=log_schema.strip())
    problems = options.problems()
    if problems:
        st.error("; ".join(problems))
        return None, tables
    if not tables:
        st.info("Pick at least one table.")
        return None, tables
    return options, tables


# ---- 3. the preview -------------------------------------------------------------------

def _signature(tables, options: Options, checks) -> tuple:
    return (tuple(tables), options.signature(), tuple(sorted(c.id for c in checks)))


def _preview(checks, tables, options: Options) -> None:
    if st.button("Preview what would move", key="wh_preview"):
        bar = st.progress(0.0, text="Reading the bad rows...")

        def progress(done: int, total: int, note: str) -> None:
            bar.progress(done / total, text=f"{done} of {total}: {note}")

        policy = default_policy() if options.hide_sensitive else None
        try:
            plans = plan_load(state.get("engine"), checks, tables, options, policy, progress)
            state.put(wh_plan={"sig": _signature(tables, options, checks), "plans": plans}, wh_result=None)
        except Exception as exc:
            st.error("The preview could not be made: " + " ".join(str(getattr(exc, "orig", exc)).split())[:250])
        bar.progress(1.0, text="Done.")
    plan = state.get("wh_plan")
    if plan is None:
        st.caption("Nothing is written by the preview. It only counts.")
        return
    stale = plan["sig"] != _signature(tables, options, checks)
    if stale:
        st.info("You changed something since this preview. Press **Preview what would move** again.")
    plans = plan["plans"]
    movable = [p for p in plans if p.movable]
    a, b, c, d = st.columns(4)
    a.metric("Tables that will move", len(movable))
    b.metric("Clean rows", f"{sum(p.clean for p in movable):,}")
    c.metric("Rejected rows", f"{sum(p.rejected for p in movable):,}")
    d.metric("Tables not moved", len(plans) - len(movable))
    st.dataframe(plan_rows(plans), hide_index=True)
    for p in plans:
        if not p.movable:
            st.warning(f"**{p.table}** is not moved: {p.problem}")
    notes = [(p.table, check_id, why) for p in plans for check_id, why in p.ignored]
    if notes:
        with st.expander(f"{len(notes)} selected checks do not reject rows"):
            st.dataframe([{"table": t, "check": c_, "why": w} for t, c_, w in notes], hide_index=True)
    sensitive = {p.table: p.sensitive for p in plans if p.sensitive}
    if sensitive and options.hide_sensitive:
        st.caption("Will be hidden: " + "; ".join(f"{t}: {', '.join(cols)}" for t, cols in sensitive.items()))


# ---- 4. the move ----------------------------------------------------------------------

def _move(checks, options: Options, target) -> None:
    plan = state.get("wh_plan")
    ready = plan is not None and plan["sig"] == _signature(st.session_state.get("wh_tables", []), options, checks)
    if target is None:
        st.info("Connect to a warehouse in step 1 first.")
    elif plan is None:
        st.info("Make a preview in step 3 first, so you see what will be written.")
    elif not ready:
        st.info("The preview is out of date. Press **Preview what would move** again.")
    movable = [p for p in (plan["plans"] if plan else []) if p.movable]
    if st.button("Move the clean rows", type="primary", key="wh_move",
                 disabled=not (ready and target is not None and movable)):
        bar = st.progress(0.0, text="Starting...")

        def progress(done: int, total: int, note: str) -> None:
            bar.progress(done / total, text=f"{done} of {total}: {note}")

        policy = default_policy() if options.hide_sensitive else None
        try:
            results = load_tables(state.get("engine"), target.engine, plan["plans"], options, policy,
                                  source_label=str(state.get("label")), progress=progress)
            proof = verify_warehouse(target.engine, plan["plans"], results, options)
            state.put(wh_result={"results": results, "proof": proof, "target": target.label, "options": options})
        except RuntimeError as exc:
            st.error(f"Nothing was written. {exc}")
        except Exception as exc:
            st.error("The move stopped: " + targets.explain(exc))
        bar.progress(1.0, text="Finished.")
    _show_result()


def _show_result() -> None:
    result = state.get("wh_result")
    if result is None:
        return
    results, proof = result["results"], result["proof"]
    loaded = [r for r in results if r.status == "loaded"]
    a, b, c, d = st.columns(4)
    a.metric("Tables moved", len(loaded))
    b.metric("Clean rows written", f"{sum(r.loaded_rows for r in loaded):,}")
    c.metric("Rejected rows", f"{sum(r.rejected_rows for r in results):,}")
    d.metric("Tables with a problem", sum(r.status == "failed" or (r.status == "loaded" and not r.verified) for r in results))
    st.dataframe(result_rows(results), hide_index=True)
    ran = [p for p in proof if p["status"] != "skipped"]
    wrong = [p for p in ran if p["failing rows"] or p["status"] != "pass"]
    if loaded and not wrong:
        st.success(f"The same {len(ran)} row-level checks run on the warehouse: 0 failing rows. "
                   f"Written to {result['target']}.")
    elif wrong:
        st.error("These checks still find failing rows in the warehouse: "
                 + ", ".join(f"{p['check']} ({p['failing rows']})" for p in wrong))
    if len(ran) < len(proof):
        st.caption(f"{len(proof) - len(ran)} checks were not run on the warehouse because they look at columns that were hidden.")
    with st.expander("The checks run on the warehouse"):
        st.dataframe(proof, hide_index=True)
    o = result["options"]
    st.caption(f"Where to look: schema {o.clean_schema} (clean rows), {o.reject_schema} (rejected rows with reject_reason), "
               f"{o.log_schema}.load_log (one line per table and load).")
