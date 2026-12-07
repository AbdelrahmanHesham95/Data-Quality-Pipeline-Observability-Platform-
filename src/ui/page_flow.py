"""The guided flow: one page, seven steps in a row.

    1 Connect   2 Scan   3 Pick   4 Stage   5 Check   6 Transform   7 Move

Connect to a database (PostgreSQL, SQL Server, Oracle or Teradata), scan it, pick the tables and the columns, copy
them into a staging database, choose the checks and run them on the copy, choose the transformations and look at
five rows before and after, then move the data into the warehouse with a new schema. The source is only read.
The whole flow can be saved as a job file (no password inside) and run again without this page.

The engine of every step is in src/flow/ (connections, catalog, selection, copy, checkpick, transform_pick, job,
runner); this file is only the page. The older pages stay in the sidebar under "Advanced".
"""
from __future__ import annotations

import re

import streamlit as st

from src.checks.definition import OPERATORS
from src.flow.catalog import catalog_rows, scan_catalog
from src.flow.check_forms import columns_on, kind_summary, only_kinds, point_sql_at_staging, run_flow_checks, sql_tables, try_sql
from src.flow.checkpick import apply_column_rows, column_rows, profile_staged, set_ticks, suggestions_for
from src.flow.fixes import FixChoice, fix_and_recheck, fix_suggestions, preview_fix
from src.flow.same_db import is_same_database, login_for_same_database, same_database_problems
from src.flow.connections import Connection, connect, preset, preset_kind, presets
from src.flow.copy import copy_tables, plan_copy
from src.flow.dialects import DATABASE_LABEL, DEFAULT_PORT, KIND_LABEL, KINDS, SCHEMA_WORD, SchemaError, dba_script, \
    ensure_schema, explain, kind_of, write_test
from src.flow.job import SAME, Job, JobError, connection_spec
from src.flow.selection import Selection, find_tables, sensitive_columns, validate_where
from src.flow.transform_pick import (add_change, change_text, changes_for, kinds_of_staged, needs_argument,
                                     parse_argument, parse_constant, preview, remove_change, transforms_yaml, HINT)
from src.results.masking import MODES, default_policy
from src.staging.mover import SCOPES, move_plan_rows, move_result_rows, move_tables, plan_move, verify_move
from src.staging.stage import StageOptions, stage_plan_rows, stage_result_rows, run_staging_checks, staged_tables
from src.staging.transform import TableTransform
from src.inspector.generic_types import GENERIC_TYPES
from src.ui.logic import BUILDER, CHECK_LABELS, build_manual_check, results_rows, selected_checks

STEPS = ["1 Connect", "2 Scan", "3 Pick", "4 Stage", "5 Check", "6 Transform", "7 Move"]
TYPE_IT = "(type the details)"
SEVERITIES = ["error", "warning", "info"]


# ---- the state of the flow -------------------------------------------------------------------------------

def _flow() -> dict:
    return st.session_state.setdefault("fl", {
        "src": None, "meta": None, "sel": Selection(), "stg": None, "plans": None, "copied": None, "staged": {},
        "small": None, "suggestions": None, "ticked": {}, "manual": [], "check_run": None, "transforms": {},
        "fixes": [], "fix_run": None, "wh": None, "move_plan": None, "move_done": None, "version": 0})


def _forget_from(flow: dict, step: str) -> None:
    """Throw away what was made after a step, because the step changed."""
    if step == "source":
        st.session_state.pop("fl_schema_staging", None)
        kept = (flow["sel"], flow["manual"], flow["transforms"], flow.get("fixes", [])) if flow.get("job_loaded") else None   # an opened job stays
        flow.update(meta=None, sel=Selection(), plans=None, copied=None, staged={}, small=None, suggestions=None,
                    ticked={}, manual=[], check_run=None, transforms={}, fixes=[], fix_run=None, move_plan=None,
                    move_done=None)
        if kept:
            flow["sel"], flow["manual"], flow["transforms"], flow["fixes"] = kept
    elif step == "selection":
        flow.update(plans=None, copied=None, staged={}, small=None, suggestions=None, ticked={}, check_run=None,
                    transforms={}, fixes=[], fix_run=None, move_plan=None, move_done=None)
    elif step == "copy":
        flow.update(small=None, suggestions=None, ticked={}, check_run=None, fix_run=None, move_plan=None,
                    move_done=None)
    elif step == "checks":
        flow.update(move_plan=None, move_done=None)


STICKY = re.compile(r"^fl_(src|stg|wh)_(kind|login_.*|host_.*|port_.*|db_.*|user_.*|password_.*|trust_.*|env)$"
                    r"|^fl_schema_|^fl_stg_same|^fl_(scope|severities|max_pct|cascade|rejects|wh_same|job_name)$")


def _init(key: str, value) -> str:
    """Give a widget its first value through the state, so the widget needs no default of its own."""
    if key not in st.session_state:
        st.session_state[key] = value
    return key


def _keep_form_values() -> None:
    """Streamlit forgets a widget that is not on the screen. The form fields must survive a visit to another step."""
    for key in [k for k in st.session_state if isinstance(k, str) and STICKY.match(k)]:
        st.session_state[key] = st.session_state[key]


def _go(step: str) -> None:
    st.session_state["fl_step"] = step


def _nav(step: str, back: bool = True, forward: bool = True, ready: bool = True) -> None:
    index = STEPS.index(step)
    left, right = st.columns([1, 1])
    if back and index > 0:
        left.button("< Back", key=f"fl_back_{index}", on_click=_go, args=(STEPS[index - 1],))
    if forward and index < len(STEPS) - 1:
        right.button("Next >", key=f"fl_next_{index}", on_click=_go, args=(STEPS[index + 1],), disabled=not ready,
                     type="primary" if ready else "secondary")


def _short(exc) -> str:
    return " ".join(str(getattr(exc, "orig", exc)).split())[:250]


# ---- the connection form (used for the source, the staging database and the warehouse) ------------------

def _connection_form(prefix: str, available: dict, env_name: str) -> tuple[Connection | None, dict | None]:
    """The form for one connection. Returns (the Connection, the job entry for it), or (None, None) while it is not usable."""
    label = st.selectbox("Database type", list(KINDS), key=f"fl_{prefix}_kind")
    kind = KINDS[label]
    logins = {key: text for key, text in available.items() if preset_kind(key) == kind}
    choice = TYPE_IT
    if logins:
        choice = st.selectbox("Login", [TYPE_IT] + list(logins.values()), key=f"fl_{prefix}_login_{kind}")
    if choice != TYPE_IT:
        key = next(k for k, text in logins.items() if text == choice)
        try:
            return preset(key), {"preset": key}
        except ValueError as exc:
            st.error(str(exc))
            return None, None
    left, right = st.columns(2)
    host = left.text_input("Server (host)", key=f"fl_{prefix}_host_{kind}", placeholder="for example 10.0.0.5")
    port = right.number_input("Port", min_value=1, max_value=65535, key=_init(f"fl_{prefix}_port_{kind}", DEFAULT_PORT[kind]))
    database = left.text_input(DATABASE_LABEL[kind], key=f"fl_{prefix}_db_{kind}")
    user = right.text_input("User name", key=f"fl_{prefix}_user_{kind}")
    password = left.text_input("Password", type="password", key=f"fl_{prefix}_password_{kind}",
                               help="Kept only while this browser tab is open. It is never written to a file.")
    trust = right.checkbox("Trust the server certificate", key=_init(f"fl_{prefix}_trust_{kind}", True)) \
        if kind == "mssql" else True
    env = st.text_input("Name of the setting that will hold the password when this is run as a job",
                        key=_init(f"fl_{prefix}_env", env_name))
    connection = Connection(kind, host, int(port), database, user, password, trust)
    return connection, connection_spec(connection, env)


def _same_database_form(source: dict) -> tuple[Connection | None, dict | None]:
    """The form for staging in the source's own database: only the second login (the one that may write) is asked for."""
    src = source["conn"]
    st.info(f"The staging copy goes into the same database as the source ({KIND_LABEL.get(src.kind, src.kind)} on "
            f"{src.host}:{src.port}/{src.database}), in a new schema. The source login stays read-only, so this needs a "
            "second login that is allowed to create tables there.")
    spec = source.get("spec") or {}
    if spec.get("preset"):
        try:
            writer = preset(spec["preset"], writer=True)
        except Exception:
            writer = None
        if writer is not None:
            choice = st.selectbox("Login", [TYPE_IT, f"{writer.user} (the lab login that can write)"],
                                  key="fl_stg_same_login")
            if choice != TYPE_IT:
                return writer, {"preset": spec["preset"], "writer": True}
    left, right = st.columns(2)
    user = left.text_input("User name of the login that can write", key="fl_stg_same_user")
    password = right.text_input("Password", type="password", key="fl_stg_same_password",
                                help="Kept only while this browser tab is open. It is never written to a file.")
    env = st.text_input("Name of the setting that will hold the password when this is run as a job",
                        key=_init("fl_stg_same_env", "DQ_STAGING_PASSWORD"))
    connection = login_for_same_database(src, user, password)
    return connection, connection_spec(connection, env)


def _show_note(connection: Connection | None) -> None:
    if connection is not None and connection.note:
        st.warning(connection.note)


# ---- the page --------------------------------------------------------------------------------------------

def render() -> None:
    st.title("Guided flow: from any database to the warehouse")
    flow = _flow()
    _keep_form_values()
    if flow.get("goto"):
        st.session_state["fl_step"] = flow.pop("goto")
    st.radio("Step", STEPS, horizontal=True, key="fl_step", label_visibility="collapsed")
    _summary(flow)
    step = st.session_state.get("fl_step", STEPS[0])
    {"1 Connect": _step_connect, "2 Scan": _step_scan, "3 Pick": _step_pick, "4 Stage": _step_stage,
     "5 Check": _step_check, "6 Transform": _step_transform, "7 Move": _step_move}[step](flow)


def _summary(flow: dict) -> None:
    parts = [f"Source: {flow['src']['conn'].label}" if flow["src"] else "Source: not connected",
             f"{len(flow['sel'].picks)} tables picked", f"{len(flow['staged'])} staged",
             f"{len(selected_checks(flow['suggestions'] or [], flow['ticked'], flow['manual']))} checks"]
    st.caption("   |   ".join(parts))


# ---- 1. connect ------------------------------------------------------------------------------------------

def _step_connect(flow: dict) -> None:
    st.subheader("1. Connect to the database you want to copy from")
    st.write("PostgreSQL, SQL Server, Oracle or Teradata. The tool only **reads** the source, so use a login that can "
             "read but not change anything.")
    _open_job(flow)
    connection, spec = _connection_form("src", presets(), "DQ_SOURCE_PASSWORD")
    _show_note(connection)
    if st.button("Connect", type="primary", key="fl_src_connect", disabled=connection is None):
        with st.spinner("Connecting..."):
            engine, why = connect(connection)
        if engine is None:
            st.error(why)
        else:
            _forget_from(flow, "source")
            flow["src"] = {"conn": connection, "engine": engine, "spec": spec}
            flow["goto"] = STEPS[1]                      # the step row is already drawn: it changes on the next run
            st.rerun()
    if flow["src"]:
        st.success(f"Connected: {flow['src']['conn'].label}")
    _nav("1 Connect", back=False, ready=bool(flow["src"]))


def _open_job(flow: dict) -> None:
    with st.expander("Open a saved job"):
        st.caption("A job file holds the tables, columns, checks and transformations you chose, and where everything "
                   "goes. It holds no password: type the password again after opening it.")
        upload = st.file_uploader("Job file", type=["yml", "yaml"], key="fl_job_file")
        if upload is not None and st.button("Open this job", key="fl_job_open"):
            try:
                job = Job.from_yaml(upload.getvalue().decode("utf-8"))
            except (JobError, UnicodeDecodeError) as exc:
                st.error(f"That file was not accepted: {exc}")
                return
            _apply_job(flow, job)
            st.rerun()


def _apply_job(flow: dict, job: Job) -> None:
    """Fill the page with what a job file holds (not the passwords)."""
    _forget_from(flow, "source")
    flow["src"] = None
    flow["stg"] = None
    flow["wh"] = None
    for prefix, spec in (("src", job.source), ("stg", job.staging), ("wh", None if job.warehouse == SAME else job.warehouse)):
        if not spec or spec.get("preset"):
            continue
        kind = spec.get("kind", "postgresql")
        st.session_state[f"fl_{prefix}_kind"] = KIND_LABEL.get(kind, "PostgreSQL")
        st.session_state[f"fl_{prefix}_login_{kind}"] = TYPE_IT
        st.session_state[f"fl_{prefix}_host_{kind}"] = spec.get("host", "")
        st.session_state[f"fl_{prefix}_port_{kind}"] = int(spec.get("port") or DEFAULT_PORT.get(kind, 1))
        st.session_state[f"fl_{prefix}_db_{kind}"] = spec.get("database", "")
        st.session_state[f"fl_{prefix}_user_{kind}"] = spec.get("user", "")
        st.session_state[f"fl_{prefix}_env"] = spec.get("password_env", "")
    flow["sel"] = job.selection
    flow["manual"] = list(job.checks)
    flow["transforms"] = dict(job.transforms)
    flow["fixes"] = list(job.fixes)
    flow["job_loaded"] = job
    flow["version"] += 1
    for key, value in job.schemas.items():
        st.session_state[f"fl_schema_{key}"] = value
    move = job.move
    st.session_state["fl_scope"] = move.get("scope", "clean")
    st.session_state["fl_severities"] = list(move.get("severities", ["error", "warning"]))
    st.session_state["fl_max_pct"] = float(move.get("max_reject_pct", 50.0))
    st.session_state["fl_cascade"] = bool(move.get("cascade", True))
    st.session_state["fl_rejects"] = bool(move.get("copy_rejects", True))
    st.session_state["fl_wh_same"] = job.warehouse == SAME
    together = bool(job.source and job.staging and not job.source.get("preset") and not job.staging.get("preset")
                    and all(str(job.source.get(k, "")).strip().lower() == str(job.staging.get(k, "")).strip().lower()
                            for k in ("kind", "host", "database"))
                    and int(job.source.get("port") or 0) == int(job.staging.get("port") or 0))
    st.session_state["fl_stg_same"] = together
    if together:
        st.session_state["fl_stg_same_user"] = job.staging.get("user", "")
        st.session_state["fl_stg_same_env"] = job.staging.get("password_env", "")


# ---- 2. scan ---------------------------------------------------------------------------------------------

def _step_scan(flow: dict) -> None:
    st.subheader("2. Scan the database")
    if not flow["src"]:
        st.info("Connect to a database first (step 1).")
        return _nav("2 Scan", ready=False)
    engine = flow["src"]["engine"]
    if st.button("Scan the database", type="primary", key="fl_scan"):
        with st.status("Reading schemas, tables, columns, keys and relations...", expanded=True) as status:
            try:
                meta = scan_catalog(engine, flow["src"]["conn"].database or flow["src"]["conn"].host)
            except Exception as exc:
                status.update(label="The scan failed", state="error")
                st.error(explain(exc, kind_of(engine), flow["src"]["conn"].password))
                meta = None
            if meta is not None:
                _forget_from(flow, "source")
                flow["meta"] = meta
                flow.pop("job_loaded", None)
                status.update(label=f"Scanned {len(meta.tables)} tables", state="complete")
    meta = flow["meta"]
    if meta is not None:
        tables = [t for t in meta.tables if t.kind == "table"]
        a, b, c, d, e = st.columns(5)
        a.metric("Schemas", len(meta.schemas))
        b.metric("Tables", len(tables))
        c.metric("Views", len(meta.tables) - len(tables))
        d.metric("Columns", sum(len(t.columns) for t in meta.tables))
        e.metric("Relations", len(meta.relationships))
        st.dataframe(catalog_rows(meta), hide_index=True)
    _nav("2 Scan", ready=meta is not None)


# ---- 3. pick ---------------------------------------------------------------------------------------------

def _step_pick(flow: dict) -> None:
    st.subheader("3. Pick what to copy")
    meta, sel = flow["meta"], flow["sel"]
    if meta is None:
        st.info("Scan the database first (step 2).")
        return _nav("3 Pick", ready=False)
    left, middle, right, last = st.columns(4)
    schemas = left.multiselect("Only these schemas", sorted({t.schema for t in meta.tables}), key="fl_pick_schemas")
    words = middle.text_input("Table name contains", key="fl_pick_words")
    column = right.text_input("Has a column called", key="fl_pick_column")
    kinds = last.multiselect("Include", ["table", "view"], key=_init("fl_pick_kinds", ["table"]))
    shown = find_tables(meta, words, schemas, kinds, column)
    a, b, _ = st.columns([1, 1, 3])
    if a.button(f"Add all {len(shown)} shown tables", key="fl_pick_all", disabled=not shown):
        for t in shown:
            sel.add(t.full_name)
        flow["version"] += 1
        _forget_from(flow, "selection")
        st.rerun()
    if b.button("Remove all shown tables", key="fl_pick_none", disabled=not shown):
        for t in shown:
            sel.remove(t.full_name)
        flow["version"] += 1
        _forget_from(flow, "selection")
        st.rerun()
    options = sorted({t.full_name for t in shown} | set(sel.picks))
    chosen = st.multiselect("Tables to copy", options, key=_init(f"fl_pick_tables_{flow['version']}", list(sel.picks)))
    if set(chosen) != set(sel.picks):
        for name in list(sel.picks):
            if name not in chosen:
                sel.remove(name)
        for name in chosen:
            sel.add(name)
        _forget_from(flow, "selection")
    if not sel.picks:
        st.info("Choose at least one table.")
        return _nav("3 Pick", ready=False)

    st.markdown("**Columns, rows and sensitive values of one table**")
    focus = st.selectbox("Table", list(sel.picks), key="fl_focus")
    _table_details(flow, focus)
    problems = sel.problems(meta)
    st.dataframe(sel.summary(meta), hide_index=True)
    for why in problems:
        st.error(why)
    _nav("3 Pick", ready=not problems)


def _table_details(flow: dict, name: str) -> None:
    meta, sel = flow["meta"], flow["sel"]
    table, pick = meta.table(name), sel.picks[name]
    names = [c.name for c in table.columns]
    keys = list(table.primary_key)
    key = f"fl_cols_{name}_{flow['version']}"
    c1, c2, _ = st.columns([1, 1, 4])
    if c1.button("All columns", key=f"fl_allcols_{name}"):
        st.session_state[key] = names
        st.rerun()
    if c2.button("Only the key", key=f"fl_keycols_{name}"):
        st.session_state[key] = keys
        st.rerun()
    default = names if pick.columns is None else [n for n in names if n in pick.columns or n in keys]
    cols = st.multiselect("Columns to copy", names, key=_init(key, default),
                          help="The key columns are always copied: they tell the rows apart.")
    pick.columns = None if set(cols) | set(keys) >= set(names) else [c for c in cols]
    chosen = pick.chosen(table)

    suggested = {c: m for c, m in sensitive_columns(table).items() if c in chosen}
    if suggested:
        st.caption("These columns look sensitive: " + ", ".join(f"{c} ({m})" for c, m in suggested.items()))
    hide_keys = {mode: f"fl_hide_{mode}_{name}_{flow['version']}" for mode in MODES}

    def hide_suggested() -> None:
        for mode in MODES:
            st.session_state[hide_keys[mode]] = [c for c, m in suggested.items() if m == mode]

    st.button("Hide the suggested columns", key=f"fl_hide_suggested_{name}", on_click=hide_suggested,
              disabled=not suggested)
    words = {"hash": "a fingerprint (the same value gives the same fingerprint)",
             "shape": "its shape (letters and digits become *)", "redact": "[REDACTED]"}
    hidden: dict[str, str] = {}
    columns = st.columns(len(MODES))
    for box, mode in zip(columns, MODES):
        options = [c for c in chosen if c not in keys]
        default = [c for c, m in pick.hide.items() if m == mode and c in options]
        picked = box.multiselect(f"Hide: {words[mode]}", options, key=_init(hide_keys[mode], default))
        for column in picked:
            hidden[column] = mode
    pick.hide = hidden
    left, right = st.columns([3, 1])
    pick.where = left.text_input("Only the rows where (optional)", key=_init(f"fl_where_{name}_{flow['version']}", pick.where),
                                 placeholder="for example  status = 'ACTIVE'")
    pick.row_limit = int(right.number_input("Only the first N rows (0 = all)", min_value=0, step=1000,
                                            key=_init(f"fl_limit_{name}_{flow['version']}", int(pick.row_limit))))
    for why in validate_where(pick.where):
        st.error(why)

# ---- 4. stage --------------------------------------------------------------------------------------------

def _safe_schema(text_: str) -> str:
    return re.sub(r"[^a-z0-9_]+", "_", text_.lower()).strip("_") or "source"


def _step_stage(flow: dict) -> None:
    st.subheader("4. Copy the picked tables into a staging database")
    meta, sel = flow["meta"], flow["sel"]
    if meta is None or not sel.picks or sel.problems(meta):
        st.info("Pick the tables first (step 3).")
        return _nav("4 Stage", ready=False)
    st.write("Staging is the first stop: an exact copy of what you picked, nothing rejected, nothing changed (except the "
             "columns you chose to hide). It can be any of the four databases. The checks run on this copy, so the "
             "source is not asked again.")
    same = st.radio("Where does the staging copy go?", [False, True], key=_init("fl_stg_same", False), horizontal=True,
                    format_func=lambda v: "The same database as the source (a new schema)" if v else "Another database")
    if flow["stg"] and bool(flow["stg"].get("same")) != bool(same):
        flow["stg"] = None
        _forget_from(flow, "selection")
    if same:
        connection, spec = _same_database_form(flow["src"])
    else:
        connection, spec = _connection_form("stg", presets(for_target=True), "DQ_STAGING_PASSWORD")
    _show_note(connection)
    if st.button("Connect to the staging database", key="fl_stg_connect", disabled=connection is None):
        with st.spinner("Connecting..."):
            engine, why = connect(connection)
        if engine is None:
            st.error(why)
        else:
            flow["stg"] = {"conn": connection, "engine": engine, "spec": spec, "same": bool(same)}
            _forget_from(flow, "selection")
            st.rerun()
    stg = flow["stg"]
    if not stg:
        return _nav("4 Stage", ready=False)
    st.success(f"Connected: {stg['conn'].label}")
    if stg["conn"].host.lower().endswith((".windows.net", ".amazonaws.com", ".azure.com")):
        st.warning("This staging database is in the cloud: the rows you copy leave this computer.")
    default = "stg_" + _safe_schema(flow["src"]["conn"].database or flow["src"]["conn"].host)
    word = SCHEMA_WORD[stg["conn"].kind]
    schema = st.text_input(f"Name of the staging {word}", key=_init("fl_schema_staging", default), help="Put the source in the name (stg_sqlserver, stg_oracle) so "
                           "two sources never share a staging area.")
    options = StageOptions(stage_schema=schema.strip())
    for why in options.problems():
        st.error(why)
    wrong, careful = same_database_problems(flow["src"]["conn"], stg["conn"], options.stage_schema, meta)
    for why in wrong:
        st.error(why)
    for why in careful:
        st.warning(why)
    blocked = bool(options.problems()) or bool(wrong)
    if st.button("Test that this login can write there", key="fl_stg_test", disabled=blocked):
        ok, why = write_test(stg["engine"], options.stage_schema, stg["conn"].user)
        if ok:
            st.success("A table was created, filled and dropped. Staging can be written.")
        else:
            st.error(why)
            if stg["conn"].kind in ("oracle", "teradata"):
                st.code(dba_script(stg["conn"].kind, [options.stage_schema], stg["conn"].user), language="sql")
    st.warning("The staging copy holds the real values of every column you did not hide. Treat it like the source.")
    signature = (options.signature(), str(sel.to_dict()), stg["conn"].label)
    if st.button("Preview the copy", key="fl_preview", disabled=blocked):
        try:
            flow["plans"] = {"sig": signature, "rows": plan_copy(flow["src"]["engine"], sel, meta, options)}
        except Exception as exc:
            st.error("The preview could not be made: " + _short(exc))
    plan = flow["plans"]
    if plan is not None:
        stale = plan["sig"] != signature
        if stale:
            st.info("You changed something since this preview. Press **Preview the copy** again.")
        plans = plan["rows"]
        a, b, c = st.columns(3)
        a.metric("Tables to copy", sum(p.stageable for p in plans))
        b.metric("Rows", f"{sum(p.rows for p in plans if p.stageable):,}")
        c.metric("Tables that cannot be copied", sum(not p.stageable for p in plans))
        st.dataframe(stage_plan_rows(plans), hide_index=True)
        if st.button("Copy into staging", type="primary", key="fl_copy",
                     disabled=stale or not any(p.stageable for p in plans)):
            bar = st.progress(0.0, text="Starting...")

            def progress(done: int, total: int, note: str) -> None:
                bar.progress(done / total, text=f"{done} of {total}: {note}")

            try:
                policy = default_policy() if any(p.hide for p in sel.picks.values()) else None
                results = copy_tables(flow["src"]["engine"], stg["engine"], plans, sel, options,
                                      flow["src"]["conn"].label, policy, stg["conn"].user, progress)
                staged = {k: v for k, v in staged_tables(stg["engine"], options).items() if k in sel.picks}
                _forget_from(flow, "copy")
                flow["copied"] = {"results": results, "options": options, "label": stg["conn"].label}
                flow["staged"] = staged
            except Exception as exc:
                st.error("Nothing was copied. " + explain(exc, kind_of(stg["engine"])))
            bar.progress(1.0, text="Finished.")
    done = flow["copied"]
    if done is not None:
        results = done["results"]
        ok = [r for r in results if r.status == "staged"]
        st.dataframe(stage_result_rows(results), hide_index=True)
        if ok and all(r.verified for r in ok):
            st.success(f"{len(ok)} tables are in staging in {done['label']}, with the same number of rows as the source.")
    _nav("4 Stage", ready=bool(flow["staged"]))


# ---- 5. check --------------------------------------------------------------------------------------------

def _step_check(flow: dict) -> None:
    st.subheader("5. Choose the checks and run them on the staging copy")
    if not flow["staged"]:
        st.info("Copy the tables into staging first (step 4).")
        return _nav("5 Check", ready=False)
    stg, sel = flow["stg"], flow["sel"]
    if st.button("Look at the staged data and suggest checks", type="primary", key="fl_suggest"):
        with st.spinner("Reading the staging copy..."):
            small = sel.narrow(flow["meta"])
            profile_staged(stg["engine"], small, flow["staged"])
            flow.update(small=small, suggestions=suggestions_for(small, sel), ticked={}, check_run=None)
            flow["version"] += 1
    suggestions, ticked, small = flow["suggestions"], flow["ticked"], flow["small"]
    if suggestions is None:
        st.caption("The suggestions come from the structure, the relations and the data of what you copied.")
        return _nav("5 Check", ready=False)
    a, b, _ = st.columns([1, 1, 4])
    if a.button("Tick every check", key="fl_tick_all"):
        set_ticks(ticked, suggestions, True)
        flow["version"] += 1
        st.rerun()
    if b.button("Untick every check", key="fl_untick_all"):
        set_ticks(ticked, suggestions, False)
        flow["version"] += 1
        st.rerun()
    with st.expander("Or choose by kind of check"):
        summary = kind_summary(suggestions, ticked)
        st.dataframe([{"kind of check": r["label"], "suggested": r["suggested"], "on": r["on"]} for r in summary],
                     hide_index=True)
        kinds = st.multiselect("Use only these kinds of check", [r["kind"] for r in summary], format_func=CHECK_LABELS.get,
                               key=_init(f"fl_kinds_{flow['version']}", [r["kind"] for r in summary if r["on"]]))
        if st.button("Use only these kinds", key="fl_kinds_apply"):
            only_kinds(suggestions, ticked, kinds)
            flow["version"] += 1
            st.rerun()
    st.write("Open a table, and choose **the columns that should be checked**. Every check suggested for a column is "
             "on while the column is chosen.")
    for name in sorted(flow["staged"]):
        table = small.table(name)
        rows = column_rows(table, suggestions, ticked)
        offered = [r["column"] for r in rows if r["n"]]
        if not offered:
            continue
        working = columns_on(name, suggestions, ticked)
        on = [r["column"] for r in rows if r["n"] and r["column"] in working]
        with st.expander(f"{name}: {len(on)} of {len(offered)} columns checked"):
            st.dataframe([{"column": r["column"], "type": r["kind"], "suggested checks": r["suggested"]}
                          for r in rows if r["n"]], hide_index=True)
            picked = st.multiselect("Columns to check", offered, key=_init(f"fl_checkcols_{name}_{flow['version']}", on))
            for r in rows:
                r["check"] = r["column"] in picked
            apply_column_rows(name, [r for r in rows if r["n"] and (r["column"] in picked) != (r["column"] in on)],
                              suggestions, ticked)
    _add_check(flow)
    checks = selected_checks(suggestions, ticked, flow["manual"])
    st.write(f"**{len(checks)} checks** will run.")
    if st.button("Run the checks on the staging copy", type="primary", key="fl_run_checks", disabled=not checks):
        bar = st.progress(0.0, text="Running...")

        def progress(done: int, total: int, result) -> None:
            bar.progress(done / total, text=f"{done} of {total}: {result.check_id}")

        try:
            results, left_out, ran = run_flow_checks(stg["engine"], checks, flow["staged"], progress)
            flow["check_run"] = {"results": results, "left_out": left_out, "ran": ran}
            flow["fix_run"] = None
            _forget_from(flow, "checks")
        except Exception as exc:
            st.error("The checks could not be run: " + _short(exc))
        bar.progress(1.0, text="Finished.")
    run = flow["check_run"]
    if run is not None:
        results = run["results"]
        a, b, c, d = st.columns(4)
        a.metric("Checks run", len(results))
        b.metric("Pass", sum(r.status == "pass" for r in results))
        c.metric("Fail", sum(r.status == "fail" for r in results))
        d.metric("Could not run", sum(r.status == "error" for r in results))
        st.dataframe(results_rows(results), hide_index=True)
        if run["left_out"]:
            with st.expander(f"{len(run['left_out'])} checks were not run on staging"):
                st.dataframe([{"check": c_, "why": w} for c_, w in run["left_out"]], hide_index=True)
        _fix_panel(flow, checks)
    _nav("5 Check")


def _fix_panel(flow: dict, checks: list) -> None:
    """Under the results of step 5: for each check that found problems, a fix to choose, looked at before it is made.

    A fix changes the STAGING COPY only. The source is never written. The choices are kept in the job file, so a job
    that runs again makes the same fixes on its new copy, and the move then takes the fixed rows."""
    run, stg = flow["check_run"], flow["stg"]
    engine, ran = stg["engine"], run.get("ran") or []
    chosen = {f.check: f for f in flow.setdefault("fixes", [])}
    if flow.get("fix_run"):
        st.write("**Fixes made on the staging copy**")
        st.dataframe(flow["fix_run"], hide_index=True)
    if not any(r.status == "fail" for r in run["results"]):
        return
    suggestions = fix_suggestions(engine, ran, run["results"], flow["small"], flow["staged"], list(chosen.values()))
    if not suggestions:
        st.caption("No fix is suggested for this kind of database. Fix the rows in the source system, and copy again.")
        return
    with st.expander(f"Fix what failed: {len(suggestions)} checks found problems", expanded=True):
        st.write("A fix changes **the staging copy only**; the source database is never written. Choose a fix for "
                 "the checks you want to repair, look at how many rows each one would change, then make them and "
                 "the checks run again. What you choose is saved in the job file.")
        picked = []
        for s in suggestions:
            st.markdown(f"**{s.summary}**")
            for note in s.notes:
                st.caption(note)
            options = [o for o in s.options if o.key != "review" and (o.statement or o.needs_value)]
            if not options:
                st.caption("No automatic fix for this check: look at the failing rows in the Fix page, or fix them in the source.")
                continue
            titles = {o.key: o.title for o in options}
            before = chosen.get(s.check_id)
            key = _init(f"fl_fix_{s.check_id}", before.option if before and before.option in titles else "")
            option_key = st.selectbox("What to do with these rows", [""] + list(titles), key=key,
                                      format_func=lambda k, t=titles: "Leave them as they are" if not k else t[k])
            if not option_key:
                continue
            option = s.option(option_key)
            st.caption(f"{option.explanation} Risk: {option.risk}.")
            value = None
            if option.needs_value:
                start = before.value if before and before.option == option_key and before.value is not None else option.value
                value_key = f"fl_fixvalue_{s.check_id}_{option_key}"
                if option.choices:
                    value = st.selectbox("Value to use", option.choices, key=_init(
                        value_key, start if start in option.choices else option.choices[0]))
                else:
                    value = (st.text_input("Value to use", key=_init(value_key, "" if start is None else str(start)))
                             .strip() or None)
                if value is None:
                    st.warning("Type the value to use, or leave these rows as they are.")
                    continue
            picked.append(FixChoice(s.check_id, option_key, value))
        a, b = st.columns(2)
        if a.button("Preview: how many rows would change", key="fl_fix_preview", disabled=not picked):
            lines = []
            for choice in picked:
                changes, why = preview_fix(engine, ran, run["results"], choice, flow["small"], flow["staged"])
                lines.append({"check": choice.check, "fix": choice.option,
                              "rows it would change": "-" if changes is None else changes, "note": why})
            st.dataframe(lines, hide_index=True)
            st.caption("Nothing was changed: the preview is rolled back.")
        if b.button("Make these fixes and run the checks again", type="primary", key="fl_fix_apply",
                    disabled=not picked):
            bar = st.progress(0.0, text="Fixing...")

            def progress(done: int, total: int, result) -> None:
                bar.progress(done / total, text=f"Checking again, {done} of {total}: {result.check_id}")

            try:
                again, left_out, ran_again, fix_rows = fix_and_recheck(
                    engine, checks, flow["staged"], (run["results"], run["left_out"], ran), picked, flow["small"],
                    progress)
            except Exception as exc:
                st.error("The fixes could not be made: " + _short(exc))
            else:
                made = {r["check"] for r in fix_rows if r["status"] == "fixed"}
                again_ids = {c.check for c in picked}
                flow["fixes"] = [f for f in flow["fixes"] if f.check not in again_ids] + [c for c in picked if c.check in made]
                flow["check_run"] = {"results": again, "left_out": left_out, "ran": ran_again}
                flow["fix_run"] = fix_rows
                _forget_from(flow, "checks")
                st.rerun()


def _add_check(flow: dict) -> None:
    with st.expander("Add a check of your own (any kind, or your own SQL)"):
        small, staged = flow["small"], flow["staged"]
        tables = sorted(staged)
        kind = st.selectbox("What must be true?", list(CHECK_LABELS), key="fl_add_kind", format_func=CHECK_LABELS.get)
        spec = BUILDER[kind]
        table, columns, numeric = "", [], False
        if kind != "custom_sql":
            table = st.selectbox("Table", tables, key="fl_add_table")
        if spec["columns"] != "none":
            names = {c.name: f"{c.name}  ({c.generic_type})" for c in small.table(table).columns}
            column = st.selectbox("First column" if spec["columns"] == "two" else "Column", list(names),
                                  format_func=names.get, key=f"fl_add_column_{table}")
            columns = [column]
            if spec["columns"] == "two":
                second = st.selectbox("Second column", [n for n in names if n != column], format_func=names.get,
                                      key=f"fl_add_second_{table}")
                columns += [second] if second else []
            elif spec["columns"] == "many":
                columns += st.multiselect("More columns (optional)", [n for n in names if n != column],
                                          format_func=names.get, key=f"fl_add_more_{table}")
            numeric = all(c.generic_type in ("integer", "decimal") for c in small.table(table).columns
                          if c.name in columns)
        raw = {}
        if kind == "custom_sql":
            st.caption("Write the table names as {schema.table}, with the name they have in the source, and the page "
                       "points them at the staging copy. Tables you can use: "
                       + ", ".join("{" + t + "}" for t in tables))
        for name, label, input_kind, hint in spec["params"]:
            key = f"fl_add_{kind}_{name}"
            if input_kind == "table":
                raw[name] = st.selectbox(label, tables, key=key)
            elif input_kind == "ref_column":
                parent = small.table(raw.get("ref_table", ""))
                raw[name] = st.selectbox(label, [c.name for c in parent.columns] if parent else [],
                                         key=f"{key}_{raw.get('ref_table')}")
            elif input_kind == "operator":
                raw[name] = st.selectbox(label, list(OPERATORS), index=OPERATORS.index(">="), help=hint, key=key)
            elif input_kind == "types":
                raw[name] = st.multiselect(label, [t for t in GENERIC_TYPES if t != "unknown"], help=hint, key=key)
            elif input_kind == "sql":
                raw[name] = st.text_area(label, help=hint, key="fl_add_sql", height=140)
            else:
                raw[name] = st.text_input(label, help=hint, key=key)
        if kind == "custom_sql":
            if st.button("Test it on the staging copy", key="fl_add_sql_test"):
                flow["sql_test"] = try_sql(flow["stg"]["engine"], raw.get("sql", ""), staged)
            found = flow.get("sql_test")
            if found and not found["ok"]:
                st.error("It did not run: " + found["problem"])
            elif found:
                st.success(f"It ran, and it finds {found['bad_rows']} bad rows."
                           + (" The first ones are shown below." if found["rows"] else ""))
                if found["rows"]:
                    st.dataframe([dict(zip(found["columns"], row)) for row in found["rows"]], hide_index=True)
        severity = st.selectbox("How serious is a failure?", SEVERITIES, key=_init("fl_add_severity", "warning"))
        threshold = st.number_input("Failing rows allowed (%)", min_value=0.0, max_value=100.0, value=0.0, step=0.5,
                                    help="0 means any failing row fails the check.", key="fl_add_threshold")
        description = st.text_input("Describe it in your own words (optional)", key="fl_add_description")
        if st.button("Add this check", key="fl_add_check"):
            taken = {s.check.id for s in flow["suggestions"]} | {c.id for c in flow["manual"]}
            check, problems = build_manual_check(kind, table, columns, raw, severity, threshold, description, taken,
                                                 numeric=numeric)
            if kind == "custom_sql" and not problems:
                _, why = point_sql_at_staging(raw.get("sql", ""), staged)
                problems = [why] if why else []
            if problems:
                st.error("Not added: " + "; ".join(problems))
            else:
                flow["manual"].append(check)
                flow["check_run"] = None
                st.success(f"Added: {check.description}")
                st.rerun()


# ---- 6. transform ----------------------------------------------------------------------------------------

def _step_transform(flow: dict) -> None:
    st.subheader("6. Transform (optional)")
    if not flow["staged"]:
        st.info("Copy the tables into staging first (step 4).")
        return _nav("6 Transform", ready=False)
    st.write("Changes are made while the data moves on, **after** the checks, so the checks always judge the data as it "
             "really was. Choose a table, add changes, and look at five rows before and after.")
    stg = flow["stg"]
    name = st.selectbox("Table", sorted(flow["staged"]), key="fl_tr_table")
    staged_name = flow["staged"][name]
    tt = flow["transforms"].setdefault(name, TableTransform(name))
    kinds = kinds_of_staged(stg["engine"], staged_name)
    keys = [c.name for c in flow["meta"].table(name).columns if c.is_primary_key]
    changeable = [c for c in kinds if c not in keys]

    left, middle, right = st.columns(3)
    column = left.selectbox("Column", changeable, key=f"fl_tr_column_{name}") if changeable else None
    options = changes_for(kinds[column]) if column else []
    op = middle.selectbox("Change", [o for o, _ in options], key=f"fl_tr_op_{name}_{column}",
                          format_func=lambda o: f"{o}: {dict(options)[o]}") if options else None
    argument_text = right.text_input("Value", key=f"fl_tr_arg_{name}_{column}_{op}", help=HINT.get(op, ""),
                                     disabled=not (op and needs_argument(op)), placeholder=HINT.get(op, "")) if op else ""
    if st.button("Add this change", key=f"fl_tr_add_{name}", disabled=op is None):
        try:
            add_change(tt, column, op, parse_argument(op, argument_text))
            st.rerun()
        except ValueError as exc:
            st.error(str(exc))
    listed = [f"{c}: {change_text(o, a)}" for c, changes in tt.columns.items() for o, a in changes]
    if listed:
        gone = st.multiselect("Remove changes", listed, key=f"fl_tr_remove_{name}")
        if gone and st.button("Remove the chosen changes", key=f"fl_tr_remove_go_{name}"):
            for item in gone:
                c, text_ = item.split(": ", 1)
                position = [change_text(o, a) for o, a in tt.columns.get(c, [])].index(text_)
                remove_change(tt, c, position)
            st.rerun()
    with st.expander("Rename, drop or add columns"):
        a, b = st.columns(2)
        old = a.selectbox("Rename column", [""] + list(kinds), key=f"fl_tr_rename_old_{name}")
        new = b.text_input("to", key=f"fl_tr_rename_new_{name}")
        if st.button("Set the new name", key=f"fl_tr_rename_go_{name}", disabled=not (old and new.strip())):
            tt.rename[str(old)] = new.strip()
            st.rerun()
        tt.drop = st.multiselect("Do not move these columns", changeable,
                                 key=_init(f"fl_tr_drop_{name}", [c for c in tt.drop if c in changeable]))
        c1, c2 = st.columns(2)
        add_name = c1.text_input("Add a column called", key=f"fl_tr_add_name_{name}")
        add_value = c2.text_input("with the value (a text, a number, true or false, or $now)", key=f"fl_tr_add_value_{name}")
        if st.button("Add the column", key=f"fl_tr_add_col_{name}", disabled=not (add_name.strip() and add_value != "")):
            tt.add[add_name.strip()] = parse_constant(add_value)
            st.rerun()
        if tt.rename or tt.add:
            st.caption("Now: " + "; ".join([f"rename {a_} to {b_}" for a_, b_ in tt.rename.items()]
                                           + [f"add {k} = {v}" for k, v in tt.add.items()]))
            if st.button("Clear the renames and added columns", key=f"fl_tr_clear_{name}"):
                tt.rename.clear()
                tt.add.clear()
                st.rerun()
    shown = preview(stg["engine"], staged_name, tt, keys)
    for problem in shown["problems"]:
        st.error(problem)
    if shown["before"]:
        a, b = st.columns(2)
        a.markdown("**Before** (as staged)")
        a.dataframe(shown["before"], hide_index=True)
        b.markdown("**After** (as it will move)")
        b.dataframe(shown["after"], hide_index=True)
    used = {n: t for n, t in flow["transforms"].items() if not t.empty}
    if used:
        text_ = transforms_yaml(used, "# Transformations made on the guided page")
        with st.expander("The transformation file"):
            st.code(text_, language="yaml")
        st.download_button("Download this transformation file", text_, file_name="my_transforms.yml", mime="text/yaml")
    _nav("6 Transform")


# ---- 7. move ---------------------------------------------------------------------------------------------

def _build_job(flow: dict, options: dict) -> Job:
    job = Job(name=options["name"], source=flow["src"]["spec"], staging=flow["stg"]["spec"],
              warehouse=SAME if options["same"] else (flow["wh"] or {}).get("spec", {}),
              schemas={"staging": flow["copied"]["options"].stage_schema if flow["copied"] else "stg",
                       **options["schemas"]},
              selection=flow["sel"], checks=selected_checks(flow["suggestions"] or [], flow["ticked"], flow["manual"]),
              transforms={n: t for n, t in flow["transforms"].items() if not t.empty}, move=options["move"])
    ids = {c.id for c in job.checks}
    job.fixes = [f for f in flow.get("fixes", []) if f.check in ids]
    return job


def _step_move(flow: dict) -> None:
    st.subheader("7. Move the data into the warehouse")
    if not flow["staged"]:
        st.info("Copy the tables into staging first (step 4).")
        return _nav("7 Move", ready=False, forward=False)
    stg = flow["stg"]
    same = st.radio("Where does the data go?", [True, False], key=_init("fl_wh_same", True), horizontal=True,
                    format_func=lambda v: "The staging database (new schemas)" if v else "Another database")
    wh_engine, wh_conn = stg["engine"], stg["conn"]
    if not same:
        connection, spec = _connection_form("wh", presets(for_target=True), "DQ_WAREHOUSE_PASSWORD")
        _show_note(connection)
        if st.button("Connect to the warehouse", key="fl_wh_connect", disabled=connection is None):
            with st.spinner("Connecting..."):
                engine, why = connect(connection)
            if engine is None:
                st.error(why)
            else:
                flow["wh"] = {"conn": connection, "engine": engine, "spec": spec}
                flow["move_plan"] = None
                st.rerun()
        if not flow["wh"]:
            return _nav("7 Move", forward=False)
        wh_engine, wh_conn = flow["wh"]["engine"], flow["wh"]["conn"]
        st.success(f"Connected: {wh_conn.label}")
    word = SCHEMA_WORD[wh_conn.kind]
    a, b, c = st.columns(3)
    clean = a.text_input(f"Name of the new {word} for the clean data", key=_init("fl_schema_clean", "curated"))
    reject = b.text_input("Rejected rows", key=_init("fl_schema_reject", "curated_reject"))
    log = c.text_input("Load log", key=_init("fl_schema_log", "dq_load"))
    scope = st.radio("What moves", list(SCOPES), key=_init("fl_scope", "clean"), format_func=lambda k: SCOPES[k])
    d, e = st.columns(2)
    severities = d.multiselect("Checks of these severities reject a row", SEVERITIES,
                               key=_init("fl_severities", ["error", "warning"]))
    max_pct = e.number_input("Do not move a table when more than this share is rejected (%)", min_value=0.0,
                             max_value=100.0, step=5.0, key=_init("fl_max_pct", 50.0))
    f, g = st.columns(2)
    cascade = f.checkbox("Reject a row whose parent row is rejected", key=_init("fl_cascade", True))
    rejects = g.checkbox("Keep the rejected rows in their own tables", key=_init("fl_rejects", True))
    schemas = {"clean": clean.strip(), "reject": reject.strip(), "log": log.strip()}
    move_settings = {"scope": scope, "severities": list(severities), "max_reject_pct": float(max_pct),
                     "cascade": bool(cascade), "copy_rejects": bool(rejects)}
    job = _build_job(flow, {"name": st.session_state.get("fl_job_name", "my_job"), "same": same, "schemas": schemas,
                            "move": move_settings})
    options = job.move_options()
    for why in options.problems():
        st.error(why)
    if same and flow["copied"] and flow["copied"]["options"].stage_schema in (clean, reject, log):
        st.error("The staging schema and the new schemas must have different names when they are in one database.")
    if st.button("Test that the warehouse can be written", key="fl_wh_test", disabled=bool(options.problems())):
        _test_warehouse(wh_engine, wh_conn, [options.clean_schema, options.reject_schema, options.log_schema])
    checks = selected_checks(flow["suggestions"] or [], flow["ticked"], flow["manual"])
    transforms = {n: t for n, t in flow["transforms"].items() if not t.empty}
    signature = (options.signature(), tuple(sorted(flow["staged"])), transforms_yaml(transforms), tuple(c.id for c in checks),
                 wh_conn.label)
    if st.button("Preview the move", key="fl_move_preview", disabled=bool(options.problems())):
        try:
            plan = plan_move(stg["engine"], checks, flow["staged"], options)
            flow["move_plan"] = {"sig": signature, "plan": plan}
        except Exception as exc:
            st.error("The preview could not be made: " + _short(exc))
    shown = flow["move_plan"]
    if shown is not None:
        stale = shown["sig"] != signature
        if stale:
            st.info("You changed something since this preview. Press **Preview the move** again.")
        st.dataframe(move_plan_rows(shown["plan"]), hide_index=True)
        for check_id, why in shown["plan"].left_out:
            if why.startswith("custom SQL"):
                why = "a SQL check is run and reported on the staging copy, and it never rejects single rows"
            st.caption(f"Left out: {check_id} ({why})")
        if st.button("Move the data", type="primary", key="fl_move", disabled=stale):
            _move(flow, shown["plan"], options, transforms, wh_engine, wh_conn, stg)
    done = flow["move_done"]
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
    _save_job(flow, job)
    _nav("7 Move", forward=False)


def _test_warehouse(engine, connection, schemas: list[str]) -> None:
    try:
        for schema in schemas:
            ensure_schema(engine, schema, connection.user)
    except SchemaError as exc:
        st.error(str(exc))
        return
    ok, why = write_test(engine, schemas[-1], connection.user)
    if ok:
        st.success(f"The schemas {', '.join(schemas)} exist and a table can be created, filled and dropped.")
    else:
        st.error(why)
        if connection.kind in ("oracle", "teradata"):
            st.code(dba_script(connection.kind, schemas, connection.user), language="sql")


def _move(flow, plan, options, transforms, wh_engine, wh_conn, stg) -> None:
    for schema in (options.clean_schema, options.reject_schema, options.log_schema):
        try:
            ensure_schema(wh_engine, schema, wh_conn.user)
        except SchemaError as exc:
            st.error(str(exc))
            return
    bar = st.progress(0.0, text="Starting...")

    def progress(done: int, total: int, note: str) -> None:
        bar.progress(done / total, text=f"{done} of {total}: {note}")

    try:
        results, made = move_tables(stg["engine"], wh_engine, plan, options, transforms, flow["src"]["conn"].label, progress)
        proof = verify_move(wh_engine, plan, results, options, made)
        flow["move_done"] = {"results": results, "proof": proof, "label": wh_conn.label}
    except Exception as exc:
        st.error("Nothing was moved. " + explain(exc, kind_of(wh_engine)))
    bar.progress(1.0, text="Finished.")


def _save_job(flow: dict, job: Job) -> None:
    st.markdown("**Save this flow as a job**")
    name = st.text_input("Job name", key=_init("fl_job_name", "my_job"))
    job.name = name.strip()
    problems = job.problems()
    for why in problems:
        st.caption(f"The job is not complete: {why}")
    st.download_button("Download the job file", job.to_yaml(), file_name=f"{job.name or 'job'}.yml", mime="text/yaml",
                       disabled=bool(problems), key="fl_job_download",
                       help="No password is inside. Run it again with: python -m scripts.run_flow my_job.yml")
    st.caption("Run it again later, or schedule it, with  python -m scripts.run_flow " + f"{job.name or 'job'}.yml"
               + "  (the passwords come from the settings named in the file).")
