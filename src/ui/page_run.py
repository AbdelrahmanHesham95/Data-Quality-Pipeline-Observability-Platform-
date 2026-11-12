"""Page 3: run the selected checks, with a progress bar, then look at the rows that have problems."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from src.checks.runner import run_checks, summarize
from src.results.csv_export import MAX_ROWS, csv_name, hide, load_bad_rows, rows_to_csv, zip_of_csvs
from src.results.masking import default_policy
from src.results.store import RunInfo
from src.ui import state
from src.ui.logic import apply_threshold, results_rows, selected_checks


def render() -> None:
    st.title("3. Run")
    if state.need_scan():
        return
    meta = state.get("meta")
    suggestions = state.get("suggestions")
    if suggestions is None:
        st.info("Choose checks first: open **2. Choose checks** in the sidebar.")
        return
    checks = selected_checks(suggestions, state.get("ticked"), state.get("manual"))
    if not checks:
        st.warning("No check is selected. Go back to **2. Choose checks**.")
        return

    st.write(f"**{len(checks)} checks** will run on **{state.get('label')}**. "
             "Each one runs inside the database; only counts and a small sample come back.")
    c1, c2 = st.columns(2)
    sample = c1.number_input("Sample of bad rows kept per check", min_value=0, max_value=1000, value=20)
    tolerance = c2.number_input("Failing rows tolerated for every check without its own limit (%)",
                                min_value=0.0, max_value=100.0, value=0.0, step=0.5)

    if st.button("Run the checks", type="primary"):
        _run(meta, apply_threshold(checks, tolerance), int(sample))
    if state.get("results") is not None:
        _show_results()


def _run(meta, checks, sample: int) -> None:
    bar = st.progress(0.0, text="Starting...")

    def progress(done: int, total: int, result) -> None:
        bar.progress(done / total, text=f"Checked {done} of {total}: {result.check_id} ({result.status})")

    run = RunInfo(database_name=meta.name, dialect=meta.dialect, pack_name="web_ui")
    results = run_checks(state.get("engine"), checks, meta, sample_limit=sample, progress=progress)
    state.put(results=results, ran_checks=checks, run_info=run, excel=None)
    bar.progress(1.0, text=f"Finished {len(results)} checks.")


def _show_results() -> None:
    results = state.get("results")
    s = summarize(results)
    a, b, c, d, e = st.columns(5)
    a.metric("Passed", s["pass"])
    b.metric("Failed", s["fail"])
    c.metric("Errors", s["error"])
    d.metric("Skipped", s["skipped"])
    e.metric("Failing rows", f"{s['failed_rows']:,}")
    if s["error"]:
        st.warning("Some checks could not run. Their message is in the **problem** column.")

    show = st.multiselect("Show", ["fail", "error", "pass", "skipped"], default=["fail", "error", "pass"])
    rows = [r for r in results_rows(results) if r["status"].lower() in show]
    st.dataframe(rows, hide_index=True)

    failing = [r for r in results if r.status == "fail" and r.failed_rows]
    if failing:
        st.divider()
        _bad_rows(failing)
    st.info("Next: open **4. Save and history** to save these results or download them as Excel.")


# ---- the rows that have problems ---------------------------------------------------------

def _cache() -> dict:
    """Rows already read from the database for THIS run (a new run starts a new cache)."""
    run_id = state.get("run_info").run_id
    cache = state.get("bad_rows_cache")
    if not cache or cache["run_id"] != run_id:
        cache = {"run_id": run_id, "loaded": {}, "zip": None}
        state.put(bad_rows_cache=cache)
    return cache


def _bad_rows(failing) -> None:
    st.subheader("Rows with problems")
    st.write("Pick a check to see exactly which rows break it, and download them as a CSV file.")
    real = st.checkbox("Show real values (sensitive columns such as national ids are hidden by default)", value=False)
    if real:
        st.warning("Real values are on the screen and in the files you download. Do not share them.")
    policy = None if real else default_policy()

    by_id = {r.check_id: r for r in failing}
    check_id = st.selectbox("Check", list(by_id),
                            format_func=lambda i: f"{i}   ({by_id[i].failed_rows:,} failing rows)")
    limit = st.number_input("Most rows to load", min_value=1, max_value=MAX_ROWS, value=1000, step=1000,
                            help=f"Up to {MAX_ROWS:,}. Raise it to load more of the bad rows.")
    result = by_id[check_id]
    check = next(c for c in state.get("ran_checks") if c.id == check_id)

    cache = _cache()
    key = (check_id, int(limit))
    if key not in cache["loaded"]:
        with st.spinner("Reading the bad rows from the database..."):
            try:
                cache["loaded"][key] = load_bad_rows(state.get("engine"), check, result, int(limit))
            except Exception as exc:
                st.error("The bad rows could not be read: "
                         + " ".join(str(getattr(exc, "orig", exc)).split())[:250])
                return
    loaded = cache["loaded"][key]
    columns, rows, hidden = hide(result.table, loaded["columns"], loaded["rows"], policy)

    st.caption(f"{result.description}")
    st.write(f"**{len(rows):,} rows shown** from the **{result.failed_rows:,}** that fail this check.")
    if check.type == "unique":
        st.caption("For a uniqueness check every row of each duplicated group is listed, so you can decide "
                   "which one to keep. That is why there can be more rows than failures.")
    if loaded["cut"]:
        st.warning(f"Only the first {len(rows):,} rows are loaded. Raise **Most rows to load** to see more.")
    if hidden:
        st.caption("Hidden: " + ", ".join(f"{c} ({m})" for c, m in hidden.items()))
    st.dataframe(pd.DataFrame(rows, columns=columns), hide_index=True)
    st.download_button(f"Download these {len(rows):,} rows as CSV", rows_to_csv(columns, rows),
                       file_name=csv_name(check_id), mime="text/csv", disabled=not rows)

    st.markdown("**Every failing check at once**")
    per_file = st.number_input("Most rows per file", min_value=1, max_value=MAX_ROWS, value=MAX_ROWS, step=5000,
                               key="zip_limit")
    if st.button(f"Prepare a ZIP with a CSV for each of the {len(failing)} failing checks"):
        with st.spinner("Reading every bad row..."):
            packed = zip_of_csvs(state.get("engine"), state.get("ran_checks"), state.get("results"), policy, int(per_file))
        cache["zip"] = {**packed, "real": real}
    packed = cache["zip"]
    if packed:
        if packed["cut"]:
            st.warning("These checks have more bad rows than the limit, so their files are cut: " + ", ".join(packed["cut"]))
        name = "bad_rows_csv_REAL_VALUES.zip" if packed["real"] else "bad_rows_csv.zip"
        st.download_button(f"Download {name} ({len(packed['files'])} files and a summary)", packed["bytes"],
                           file_name=name, mime="application/zip")
