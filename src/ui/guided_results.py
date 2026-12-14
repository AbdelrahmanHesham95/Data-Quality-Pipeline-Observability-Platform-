"""Step 7 of the second guided page (src/ui/page_guided.py): what this run did.

Four numbers at the top, then four small tabs: the quality of each table before and after the fixes, what failed and what
became of it, what moved (and what was rejected), and the earlier moves written in the load log of the warehouse. There is
no button here except one download; everything is read from what the earlier steps already hold.
"""
from __future__ import annotations

import pandas as pd
import streamlit as st

from src.flow.guided_checks import check_names, outcome_rows
from src.flow.guided_results import earlier_moves, headline, move_trend, moved_rows, table_quality
from src.results.csv_export import rows_to_csv

COLORS = {"Good": "#d6f0d6", "Watch": "#fff0c2", "Poor": "#f6cfd2"}


def results_step(flow: dict) -> None:
    st.subheader("7. What this run did")
    done, run = flow["move_done"], flow["check_run"]
    if done is None or run is None:
        return st.info("Move the data first (step 6). This page then shows what the run did.")
    first = flow.get("first_run") or run["results"]
    now, results, options = run["results"], done["results"], done["options"]
    top = headline(first, now, results, flow["staged"])
    a, b, c, d = st.columns(4)
    a.metric("Tables moved", f"{top['tables moved']} of {top['tables']}")
    b.metric("Rows moved", f"{top['rows moved']:,}")
    c.metric("Rows rejected", f"{top['rows rejected']:,}")
    d.metric("Quality score", "-" if top["score now"] is None else f"{top['score now']:.1f}",
             None if top["change"] is None else f"{top['change']:+.1f} since the first run of the checks")
    proof = done["proof"]
    failed_proof = [p for p in proof if p["status"] == "fail"]
    if failed_proof:
        st.warning(f"{len(failed_proof)} of {len(proof)} proof checks failed in {done['label']}. See step 6.")
    elif proof:
        st.success(f"All {len(proof)} proof checks passed in {done['label']}: the checks, run again on the moved data, agree.")
    quality, moved = table_quality(first, now, flow["staged"]), moved_rows(results, options)
    t1, t2, t3, t4 = st.tabs(["Quality of each table", "What failed, what was fixed", "What moved", "Earlier moves"])
    with t1:
        _quality(quality)
    with t2:
        rows = outcome_rows(first, now, check_names(run["ran"]))
        if rows:
            st.dataframe(rows, hide_index=True)
        else:
            st.success("No check failed. Nothing needed a fix.")
        if flow.get("fix_run"):
            st.caption("The fixes changed the staging copy only. The source was not touched.")
    with t3:
        st.dataframe(moved, hide_index=True)
        columns = list(moved[0]) if moved else []
        if moved:
            st.download_button("Download this table as CSV", rows_to_csv(columns, [[m[c] for c in columns] for m in moved]),
                               file_name="moved_tables.csv", mime="text/csv", key="gd_results_csv")
    with t4:
        _earlier(done, options)


def _quality(quality: list[dict]) -> None:
    if not quality:
        return st.info("No table was checked.")
    st.write("The score is the share of the checks that passed, where a failed check weighs more when it is more serious "
             "(error 3, warning 2, info 1). **Good** is 95 or more, **Watch** 80 up to 95, **Poor** below 80. *Before* is the first "
             "run of the checks, *now* is the last one, after the fixes.")
    chart = pd.DataFrame({"before the fixes": [q["score before"] for q in quality], "after the fixes": [q["score now"] for q in quality]},
                         index=[q["table"] for q in quality])
    st.bar_chart(chart)
    frame = pd.DataFrame(quality)
    styled = frame.style.map(lambda v: f"background-color: {COLORS.get(v, 'transparent')}; color: #1a1a1a" if v in COLORS else "",
                             subset=["rating now"])
    st.dataframe(styled, hide_index=True)


def _earlier(done: dict, options) -> None:
    moves = earlier_moves(done["engine"], options)
    if not moves:
        return st.info("No earlier move is written in the load log of this warehouse yet.")
    st.write("Every move writes one line per table in the load log of the warehouse. Here they are, one line per move. "
             "The newest is the one you just did.")
    shown = [{**m, "when": str(m["when"])[:19]} for m in moves]
    st.dataframe([{k: v for k, v in m.items() if k != "load_id"} for m in shown], hide_index=True)
    if len(moves) > 1:
        trend = move_trend(moves)
        st.line_chart(pd.DataFrame(trend).set_index("move")[["rejected %"]])
        st.caption("Rejected rows as a share of the rows read, move after move (oldest on the left).")
