"""Page 4: save the results where you want, download every bad row, see earlier runs."""
from __future__ import annotations

import os
import tempfile

import streamlit as st

from src.results.export import export_bad_rows
from src.results.locations import build_store, parse_location, save_everywhere
from src.results.masking import default_policy, mask_sample
from src.ui import state


def render() -> None:
    st.title("4. Save and history")
    if state.need_scan():
        return
    if state.get("results") is None:
        st.info("Run the checks on page 3 to save them or download them. Earlier runs are listed below.")
    else:
        _save()
        st.divider()
        _excel()
        st.divider()
    st.subheader("Earlier runs")
    _history()


# ---- where can results go? -----------------------------------------------------------

def _places() -> list[tuple[str, str]]:
    """[(label, spec)] for the places that are possible right now."""
    places = []
    if state.get("writer_engine") is not None:
        places.append(("Inside the checked database (schema dq)", "checked"))
    if os.environ.get("OPS_DSN"):
        places.append(("This tool's own Postgres (schema dq)", "local"))
    return places


def _save() -> None:
    st.subheader("Save these results")
    st.caption("Samples of bad rows are saved with national ids, emails and similar columns hidden.")
    places = _places()
    options = [label for label, _ in places] + ["Another database (type a connection URL)"]
    picked = st.multiselect("Where to save", options, default=options[:1] if places else [])
    specs = [spec for label, spec in places if label in picked]
    if "Another database (type a connection URL)" in picked:
        url = st.text_input("Connection URL", type="password",
                            placeholder="postgresql://user:password@host:5432/database",
                            help="The URL is not shown on screen or written anywhere.")
        if url.strip():
            specs.append("url:" + url.strip())
    if not state.get("writer_engine"):
        st.caption("To save inside the checked database, enter a results login on page 1.")

    if st.button("Save", type="primary", disabled=not specs):
        policy = default_policy()
        stores, problems = {}, []
        for spec in specs:
            try:
                location = parse_location(spec)
                stores[location.label] = build_store(location, checked_engine=state.get("writer_engine"),
                                                     sample_filter=mask_sample(policy))
            except Exception as exc:
                problems.append(str(exc))
        for text in problems:
            st.error(text)
        if stores:
            outcome = save_everywhere(stores, state.get("run_info"), state.get("results"))
            for label, problem in outcome.items():
                (st.error if problem else st.success)(
                    f"{label}: " + (f"could not save ({problem})" if problem else
                                    f"saved run {state.get('run_info').run_id}"))


# ---- Excel ------------------------------------------------------------------------------

def _excel() -> None:
    st.subheader("Download every bad row as Excel")
    st.caption("One sheet per failing check with ALL its bad rows (not only the sample), plus a Summary sheet.")
    real = st.checkbox("Real values (no hiding). Only for your own use.", value=False, key="excel_real")
    if st.button("Prepare the Excel file"):
        with st.spinner("Reading every bad row..."):
            with tempfile.TemporaryDirectory() as folder:
                path = os.path.join(folder, "bad_rows.xlsx")
                info = export_bad_rows(state.get("engine"), state.get("ran_checks"), state.get("results"), path,
                                       None if real else default_policy(), state.get("run_info"))
                with open(path, "rb") as f:
                    state.put(excel={"bytes": f.read(), "real": real, "sheets": len(info["listed"]), "cut": info["cut"]})
    excel = state.get("excel")
    if excel:
        if excel["cut"]:
            st.warning("These checks have more than 50,000 bad rows; only the first 50,000 are listed: " + ", ".join(excel["cut"]))
        name = "bad_rows_REAL_VALUES.xlsx" if excel["real"] else "bad_rows.xlsx"
        st.download_button(f"Download {name} ({excel['sheets']} sheets with bad rows)", excel["bytes"], file_name=name,
                           mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


# ---- history --------------------------------------------------------------------------

def _history() -> None:
    places = [("Inside the checked database (schema dq)", "checked"), *([("This tool's own Postgres (schema dq)", "local")]
              if os.environ.get("OPS_DSN") else [])]
    label = st.selectbox("Look in", [p[0] for p in places])
    spec = dict(places)[label]
    try:
        # reading needs no write login: the read-only login can read the dq tables
        store = build_store(parse_location(spec), checked_engine=state.get("engine"))
        runs = store.list_runs(20)
    except Exception as exc:
        message = " ".join(str(getattr(exc, "orig", exc)).split())
        if any(w in message.lower() for w in ("no such table", "invalid object name", "does not exist", "not exist")):
            st.info("Nothing has been saved there yet.")
        else:
            st.warning("The saved runs could not be read: " + message[:200])
        return
    if not runs:
        st.info("Nothing has been saved there yet.")
        return
    st.dataframe([{"run": r["run_id"][:8], "started (UTC)": r["started_at"], "database": r["database_name"],
                   "pack": r["pack_name"], "checks": r["checks_total"], "failed": r["checks_failed"],
                   "errors": r["checks_error"], "failing rows": r["failed_rows_total"]} for r in runs], hide_index=True)
    chosen = st.selectbox("Open a run", [r["run_id"] for r in runs], format_func=lambda i: i[:8] + "...")
    results = store.get_results(chosen)
    st.dataframe([{"status": r["status"].upper(), "check": r["check_id"], "table": r["table_name"],
                   "failed rows": r["failed_rows"], "failed %": r["failed_pct"], "problem": r["error_message"] or ""}
                  for r in sorted(results, key=lambda r: ({"fail": 0, "error": 1}.get(r["status"], 2), r["check_id"]))],
                 hide_index=True)
