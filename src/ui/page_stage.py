"""Page 10: stage the data, check it there, and move it on (clean rows or all rows, with transformations).

The page follows the four steps on the screen:
  1. connect to the database that holds the staging copy (the same list as page 8)
  2. copy the chosen tables, exactly as they are, into the schema stg of that database
  3. run the checks you selected on page 2 on the staging copy
  4. move the data on: only the clean rows, or all rows, with the transformations you choose

The source database is only read, with the read-only login of page 1. Staging and the final data are in the
same database here (different schemas); the command line (scripts/stage_data.py) can also send the final data
to another database.
"""
from __future__ import annotations

import hashlib

import streamlit as st

from src.staging.mover import SCOPES, MoveOptions, move_plan_rows, move_result_rows, move_tables, plan_move, verify_move
from src.staging.stage import (StageOptions, plan_stage, run_staging_checks, stage_plan_rows, stage_result_rows,
                               stage_tables, staged_tables)
from src.staging.transform import TransformError, load_transforms, parse_transforms, prepare
from src.ui import page_warehouse, state
from src.ui.logic import selected_checks
from src.warehouse import targets
from src.warehouse.loader import _generic, default_tables, read_source

CURATED = {"clean_schema": "curated", "reject_schema": "curated_reject"}
EXAMPLE = "src/staging/packs/bankdemo_transforms.yml"
SEVERITIES = ["error", "warning", "info"]
TRANSFORMS = {"none": "No transformation: the rows move as they are",
              "example": "The BankDemo example (src/staging/packs/bankdemo_transforms.yml)",
              "paste": "A transformation I paste here"}


def _mine(key: str):
    """What an earlier step left in the state, only if it belongs to the database that is connected now."""
    value = state.get(key)
    return value if value is not None and value.get("label") == state.get("label") else None


def _short(exc) -> str:
    return " ".join(str(getattr(exc, "orig", exc)).split())[:250]


def render() -> None:
    st.title("10. Stage, check and move")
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
    meta = state.get("meta")
    st.write(f"This is the other way round from page 8: **first** the data is copied, as it is, from "
             f"**{state.get('label')}** (read only) into a staging area, **then** the {len(checks)} selected checks run on "
             f"that copy, and **after that** you decide what moves on: only the clean rows or all rows, with or without "
             f"transformations. The staging copy stays, so you can move again with other choices.")

    st.subheader("1. Where is the staging copy?")
    target = page_warehouse._choose_target()
    if target is not None:
        st.caption("Staging and the moved data go to this database, in the schemas stg, curated, curated_reject and "
                   "dq_load. The copy holds the real values, sensitive columns included.")

    st.subheader("2. Copy the tables into staging")
    _copy(meta, checks, target)

    st.subheader("3. Check the staging copy")
    _check(checks, target)

    st.subheader("4. Move the data")
    _move(checks, target)


# ---- 2. the copy ----------------------------------------------------------------------

def _copy(meta, checks, target) -> None:
    offered = sorted(t.full_name for t in meta.tables if t.kind == "table")
    tables = st.multiselect("Tables to copy", offered, default=default_tables(meta, checks), key="st_tables",
                            help="By default: the tables that have a selected check, and the tables those checks refer to.")
    options = StageOptions()
    if st.button("Preview the copy", key="st_preview", disabled=not tables):
        try:
            plans = plan_stage(state.get("engine"), tables, options)
            state.put(stg_plan={"label": state.get("label"), "tables": tuple(tables), "plans": plans})
        except Exception as exc:
            st.error("The preview could not be made: " + _short(exc))
    plan = _mine("stg_plan")
    if plan is None:
        st.caption("Nothing is written by the preview. It only counts.")
        return
    stale = plan["tables"] != tuple(tables)
    if stale:
        st.info("You changed the tables since this preview. Press **Preview the copy** again.")
    plans = plan["plans"]
    a, b, c = st.columns(3)
    a.metric("Tables to copy", sum(p.stageable for p in plans))
    b.metric("Rows", f"{sum(p.rows for p in plans if p.stageable):,}")
    c.metric("Tables that cannot be copied", sum(not p.stageable for p in plans))
    st.dataframe(stage_plan_rows(plans), hide_index=True)
    if st.button("Copy into staging", type="primary", key="st_copy",
                 disabled=stale or target is None or not any(p.stageable for p in plans)):
        bar = st.progress(0.0, text="Starting...")

        def progress(done: int, total: int, note: str) -> None:
            bar.progress(done / total, text=f"{done} of {total}: {note}")

        try:
            results = stage_tables(state.get("engine"), target.engine, plans, options, str(state.get("label")), progress)
            state.put(stg_result={"label": state.get("label"), "results": results, "target": target.label},
                      stg_checks=None, mv_plan=None, mv_result=None)
        except RuntimeError as exc:
            st.error(f"Nothing was copied. {exc}")
        except Exception as exc:
            st.error("The copy stopped: " + targets.explain(exc))
        bar.progress(1.0, text="Finished.")
    if target is None:
        st.info("Connect to a database in step 1 first.")
    done = _mine("stg_result")
    if done is None:
        return
    results = done["results"]
    ok = [r for r in results if r.status == "staged"]
    a, b, c = st.columns(3)
    a.metric("Tables copied", len(ok))
    b.metric("Rows in staging", f"{sum(r.staged_rows or 0 for r in ok):,}")
    c.metric("Tables with a problem", sum(r.status == "failed" or (r.status == "staged" and not r.verified) for r in results))
    st.dataframe(stage_result_rows(results), hide_index=True)
    if ok and all(r.verified for r in ok):
        st.success(f"{len(ok)} tables are in staging in {done['target']}, with the same number of rows as the source. "
                   f"The source was only read.")


# ---- 3. the checks --------------------------------------------------------------------

def _check(checks, target) -> None:
    staged = staged_tables(target.engine, StageOptions()) if target is not None else {}
    if not staged:
        st.info("Nothing is staged yet. Copy the tables in step 2.")
        return
    st.write(f"{len(staged)} tables are staged: " + ", ".join(sorted(staged)) + ".")
    if st.button("Run the checks on the staging copy", type="primary", key="st_check"):
        bar = st.progress(0.0, text="Running...")

        def progress(done: int, total: int, result) -> None:
            bar.progress(done / total, text=f"{done} of {total}: {result.check_id}")

        try:
            results, left_out, _ = run_staging_checks(target.engine, checks, staged, progress)
            state.put(stg_checks={"label": state.get("label"), "results": results, "left_out": left_out},
                      mv_plan=None, mv_result=None)
        except Exception as exc:
            st.error("The checks could not be run: " + _short(exc))
        bar.progress(1.0, text="Finished.")
    found = _mine("stg_checks")
    if found is None:
        return
    results = found["results"]
    a, b, c, d = st.columns(4)
    a.metric("Checks run", len(results))
    b.metric("Pass", sum(r.status == "pass" for r in results))
    c.metric("Fail", sum(r.status == "fail" for r in results))
    d.metric("Could not run", sum(r.status == "error" for r in results))
    st.dataframe([{"check": r.check_id, "table": r.table, "severity": r.severity, "status": r.status,
                   "rows examined": r.total_rows, "failing rows": r.failed_rows, "note": r.error} for r in results],
                 hide_index=True)
    if found["left_out"]:
        with st.expander(f"{len(found['left_out'])} selected checks were not run on staging"):
            st.dataframe([{"check": c_, "why": w} for c_, w in found["left_out"]], hide_index=True)


# ---- 4. the move ----------------------------------------------------------------------

def _transforms(staged: dict, target):
    """(the transformations or None, the text that identifies the choice). Problems are shown, never raised."""
    choice = st.radio("Transformations", list(TRANSFORMS), format_func=TRANSFORMS.get, key="mv_tx")
    if choice == "none":
        return {}, "none"
    if choice == "example":
        try:
            return load_transforms(EXAMPLE), "example"
        except TransformError as exc:
            st.error(str(exc))
            return None, "example"
    pasted = st.text_area("The transformation file (YAML)", key="mv_yaml", height=200,
                          placeholder="tables:\n  core.customer:\n    columns:\n      email: [trim, lower]")
    ident = "paste:" + hashlib.md5(pasted.encode("utf-8")).hexdigest()
    if not pasted.strip():
        st.info("Write or paste the transformation file. The changes you can use are listed in src/staging/transform.py.")
        return None, ident
    try:
        import yaml
        return parse_transforms(yaml.safe_load(pasted)), ident
    except TransformError as exc:
        st.error(str(exc))
    except Exception:
        st.error("This is not valid YAML. Check the spaces at the start of each line.")
    return None, ident


def _describe(transforms, staged, target) -> bool:
    """Show what each transformation does to its staged table. Returns True when all of them fit."""
    fine = True
    with st.expander("What the transformations do"):
        for table, tt in transforms.items():
            if table not in staged:
                st.warning(f"**{table}**: a transformation is written for it, but the table is not staged.")
                continue
            try:
                source = read_source(target.engine, staged[table])
                keys = [c.name for c in source.primary_key.columns]
                made = prepare(tt, [(c.name, _generic(c.type)[0]) for c in source.columns], keys, table)
            except Exception as exc:
                st.error(f"**{table}**: {_short(exc)}")
                fine = False
                continue
            if made.problems:
                fine = False
                st.error(f"**{table}** will not be moved: " + "; ".join(made.problems))
            else:
                st.write(f"**{table}**: " + "; ".join(made.lines))
    return fine


def _move(checks, target) -> None:
    staged = staged_tables(target.engine, StageOptions()) if target is not None else {}
    if not staged:
        st.info("Nothing is staged yet. Copy the tables in step 2.")
        return
    if _mine("stg_checks") is None:
        st.info("Run the checks on the staging copy first (step 3): they decide which rows are clean.")
        return
    scope = st.radio("What moves", list(SCOPES), format_func=SCOPES.get, key="mv_scope")
    transforms, tx_id = _transforms(staged, target)
    with st.expander("More options"):
        c1, c2 = st.columns(2)
        severities = c1.multiselect("Checks of these severities reject a row", SEVERITIES, default=["error", "warning"],
                                    key="mv_severities")
        max_pct = c2.number_input("Do not move a table when more than this share of its rows is rejected (%)",
                                  min_value=0.0, max_value=100.0, value=50.0, step=5.0, key="mv_max")
        c3, c4 = st.columns(2)
        cascade = c3.checkbox("Also reject rows whose parent row is rejected", value=True, key="mv_cascade")
        rejects = c4.checkbox("Keep the rejected rows in reject tables (scope: clean rows only)", value=True,
                              key="mv_rejects")
    options = MoveOptions(scope=scope, severities=tuple(severities), max_reject_pct=float(max_pct),
                          copy_rejects=rejects, cascade=cascade, **CURATED)
    problems = options.problems()
    if problems:
        st.error("; ".join(problems))
        return
    signature = (options.signature(), tx_id, tuple(sorted(staged)))

    if st.button("Preview the move", key="mv_preview", disabled=transforms is None):
        try:
            state.put(mv_plan={"label": state.get("label"), "sig": signature,
                               "move": plan_move(target.engine, checks, staged, options), "options": options},
                      mv_result=None)
        except Exception as exc:
            st.error("The preview could not be made: " + _short(exc))
    if transforms is None:
        st.info("Fix the transformation above first, or choose no transformation.")
    plan = _mine("mv_plan")
    if plan is None:
        st.caption("Nothing is written by the preview. It only counts.")
        return
    stale = plan["sig"] != signature
    if stale:
        st.info("You changed something since this preview. Press **Preview the move** again.")
    move = plan["move"]
    a, b, c, d = st.columns(4)
    movable = [p for p in move.plans if p.movable]
    a.metric("Tables that will move", len(movable))
    b.metric("Rows to move" if scope == "all" else "Clean rows", f"{sum(p.total if scope == 'all' else p.clean for p in movable):,}")
    c.metric("Rows that broke a check", f"{sum(p.rejected for p in movable):,}")
    d.metric("Tables not moved", len(move.plans) - len(movable))
    st.dataframe(move_plan_rows(move), hide_index=True)
    for p in move.plans:
        if not p.movable:
            st.warning(f"**{move.original[p.table]}** is not moved: {p.problem}")
    if move.left_out:
        with st.expander(f"{len(move.left_out)} selected checks are not used for this move"):
            st.dataframe([{"check": c_, "why": w} for c_, w in move.left_out], hide_index=True)
    fits = _describe(transforms, staged, target) if transforms else True
    if not fits:
        st.warning("A table with an invalid transformation is not moved; the other tables are.")

    if st.button("Move the data", type="primary", key="mv_move", disabled=stale or transforms is None or not movable):
        bar = st.progress(0.0, text="Starting...")

        def progress(done: int, total: int, note: str) -> None:
            bar.progress(done / total, text=f"{done} of {total}: {note}")

        try:
            results, made = move_tables(target.engine, target.engine, move, options, transforms,
                                        label=str(state.get("label")), progress=progress)
            proof = verify_move(target.engine, move, results, options, made)
            state.put(mv_result={"label": state.get("label"), "results": results, "proof": proof, "options": options,
                                 "made": made, "target": target.label})
        except RuntimeError as exc:
            st.error(f"Nothing was written. {exc}")
        except Exception as exc:
            st.error("The move stopped: " + targets.explain(exc))
        bar.progress(1.0, text="Finished.")
    _show_result()


def _show_result() -> None:
    result = state.get("mv_result")
    if result is None or result.get("label") != state.get("label"):
        return
    results, proof, options = result["results"], result["proof"], result["options"]
    loaded = [r for r in results if r.status == "loaded"]
    a, b, c, d = st.columns(4)
    a.metric("Tables moved", len(loaded))
    b.metric("Rows written", f"{sum(r.loaded_rows for r in loaded):,}")
    c.metric("Rows marked" if options.scope == "all" else "Rows rejected", f"{sum(r.rejected_rows for r in results):,}")
    d.metric("Tables with a problem", sum(r.status == "failed" or (r.status == "loaded" and not r.verified) for r in results))
    st.dataframe(move_result_rows(results), hide_index=True)
    ran = [p for p in proof if p["status"] != "skipped"]
    wrong = [p for p in ran if p["failing rows"] or p["status"] != "pass"]
    if loaded and not wrong:
        if options.scope == "all":
            st.success(f"Every row of {len(loaded)} tables moved, and exactly the rows that broke a check are marked in "
                       f"{'dq_reject_reason'}. Written to {result['target']}.")
        else:
            st.success(f"The same {len(ran)} row-level checks run on the moved data: 0 failing rows. "
                       f"Written to {result['target']}.")
    elif wrong:
        st.error("These look-ups on the moved data are not as expected: "
                 + ", ".join(f"{p['check']} ({p['failing rows']})" for p in wrong))
    if len(ran) < len(proof):
        st.caption(f"{len(proof) - len(ran)} checks were not run on the moved data because a transformation changed "
                   f"or dropped their columns.")
    with st.expander("The look-ups on the moved data"):
        st.dataframe(proof, hide_index=True)
    st.caption(f"Where to look: schema {options.clean_schema} (the rows), {options.reject_schema} (rejected rows with "
               f"reject_reason), {options.log_schema}.load_log (one line per table and move), and stg (the staging copy).")
