"""Phase 13.1: the guided page offers every kind of check, your own SQL, and choosing by kind of check.

Usage: python3 scripts/patch_phase13_checks.py       (from ~/dq-platform, on your computer; it needs only Python 3, no Docker)

It changes two files of Phase 12: src/ui/page_flow.py (the box "Add a check of your own", the choice by kind of
check, the way the checks of a column are shown) and src/flow/runner.py (a job runs the SQL checks too). For each
file it replaces a few exact pieces of text, then checks the result against a fingerprint. Run it twice and the
second run changes nothing ("already done").
"""
import hashlib
import sys

EDITS = {
    'src/ui/page_flow.py': [
        ('''from src.flow.catalog import catalog_rows, scan_catalog
from src.flow.checkpick import apply_column_rows, column_rows, profile_staged, set_ticks, suggestions_for
''',
         '''from src.checks.definition import OPERATORS
from src.flow.catalog import catalog_rows, scan_catalog
from src.flow.check_forms import columns_on, kind_summary, only_kinds, point_sql_at_staging, run_flow_checks, sql_tables, try_sql
from src.flow.checkpick import apply_column_rows, column_rows, profile_staged, set_ticks, suggestions_for
'''),
        ('''from src.ui.logic import build_manual_check, results_rows, selected_checks
''',
         '''from src.inspector.generic_types import GENERIC_TYPES
from src.ui.logic import BUILDER, CHECK_LABELS, build_manual_check, results_rows, selected_checks
'''),
        ('''            results, left_out, _ = run_staging_checks(stg["engine"], checks, flow["staged"], progress)
''',
         '''            results, left_out, _ = run_flow_checks(stg["engine"], checks, flow["staged"], progress)
'''),
        ('''    st.write("Open a table, and choose **the columns that should be checked**. Every check suggested for a column is "
''',
         '''    with st.expander("Or choose by kind of check"):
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
'''),
        ('''        for check_id, why in shown["plan"].left_out:
            st.caption(f"Left out: {check_id} ({why})")
''',
         '''        for check_id, why in shown["plan"].left_out:
            if why.startswith("custom SQL"):
                why = "a SQL check is run and reported on the staging copy, and it never rejects single rows"
            st.caption(f"Left out: {check_id} ({why})")
'''),
        ('''def _add_check(flow: dict) -> None:
    with st.expander("Add a check on any column"):
        small = flow["small"]
        table = st.selectbox("Table", sorted(flow["staged"]), key="fl_add_table")
        columns = [c.name for c in small.table(table).columns]
        column = st.selectbox("Column", columns, key=f"fl_add_column_{table}")
        kind = st.selectbox("Rule", ["not_null", "unique"], key="fl_add_kind",
                            format_func=lambda k: {"not_null": "must be filled in", "unique": "must be different in every row"}[k])
        severity = st.selectbox("How serious is a failure?", SEVERITIES, key=_init("fl_add_severity", "warning"))
        if st.button("Add this check", key="fl_add_check"):
            taken = {s.check.id for s in flow["suggestions"]} | {c.id for c in flow["manual"]}
            check, problems = build_manual_check(kind, table, [column], {}, severity, 0.0, "", taken)
            if problems:
                st.error("Not added: " + "; ".join(problems))
            else:
                flow["manual"].append(check)
                st.success(f"Added: {check.description}")
                st.rerun()
''',
         '''def _add_check(flow: dict) -> None:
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
'''),
        ('''        on = [r["column"] for r in rows if r["n"] and r["check"]]
''',
         '''        working = columns_on(name, suggestions, ticked)
        on = [r["column"] for r in rows if r["n"] and r["column"] in working]
'''),
        ('''            for r in rows:
                r["check"] = r["column"] in picked
            apply_column_rows(name, rows, suggestions, ticked)
''',
         '''            for r in rows:
                r["check"] = r["column"] in picked
            apply_column_rows(name, [r for r in rows if r["n"] and (r["column"] in picked) != (r["column"] in on)],
                              suggestions, ticked)
'''),
    ],
    'src/flow/runner.py': [
        ('''from src.staging.stage import run_staging_checks, stage_plan_rows, stage_result_rows, staged_tables
''',
         '''from src.flow.check_forms import run_flow_checks
from src.staging.stage import stage_plan_rows, stage_result_rows, staged_tables
'''),
        ('''    results_, left_out, _ = run_staging_checks(staging, checks, staged)
''',
         '''    results_, left_out, _ = run_flow_checks(staging, checks, staged)
'''),
    ],
}

EXPECTED = {
    "src/ui/page_flow.py": "b05e230111841ae55f5cf6c0029c8415",
    "src/flow/runner.py": "f15001fc1c266109a34b91857150e29a",
}


def main() -> int:
    problems = 0
    for path, pairs in EDITS.items():
        with open(path, encoding="utf-8") as f:
            text = f.read()
        changed = False
        for old, new in pairs:
            if new in text:
                continue                                  # this piece is already done
            if text.count(old) != 1:
                print(f"PROBLEM {path}: the text to replace is not there exactly once:\n{old[:90]}...")
                problems += 1
                break
            text = text.replace(old, new)
            changed = True
        else:
            if changed:
                with open(path, "w", encoding="utf-8") as f:
                    f.write(text)
            fingerprint = hashlib.md5(text.encode("utf-8")).hexdigest()
            state = "OK" if fingerprint == EXPECTED[path] else f"DIFFERENT (fingerprint {fingerprint})"
            print(f"{'changed' if changed else 'already done':<13} {path}  {state}")
            problems += state != "OK"
    print("\nPATCH OK" if not problems else "\nPATCH FAILED: a file with a PROBLEM or DIFFERENT line needs a look. Send me this output")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
