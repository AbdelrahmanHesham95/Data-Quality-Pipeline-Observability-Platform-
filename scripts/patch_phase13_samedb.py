"""Phase 13.3: staging in the same database as the source.

Usage: python3 scripts/patch_phase13_samedb.py       (from ~/dq-platform, on your computer; it needs only Python 3, no Docker)

It changes two files: src/ui/page_flow.py (step 4 asks "where does the staging copy go?", and for the same database it
asks only for the second login, the one that may write) and src/flow/runner.py (a job in which staging is the source's
own database refuses a schema name that the source already has, and says so in the step). For each file it replaces a
few exact pieces of text, then checks the result against a fingerprint. Run it twice and the second run changes
nothing ("already done"). The new file src/flow/same_db.py must exist first.
"""
import hashlib
import sys

EDITS = {
    'src/ui/page_flow.py': [
        ('''from src.flow.fixes import FixChoice, fix_and_recheck, fix_suggestions, preview_fix
''',
         '''from src.flow.fixes import FixChoice, fix_and_recheck, fix_suggestions, preview_fix
from src.flow.same_db import is_same_database, login_for_same_database, same_database_problems
'''),
        ('''                    r"|^fl_schema_|^fl_(scope|severities|max_pct|cascade|rejects|wh_same|job_name)$")
''',
         '''                    r"|^fl_schema_|^fl_stg_same|^fl_(scope|severities|max_pct|cascade|rejects|wh_same|job_name)$")
'''),
        ('''def _show_note(connection: Connection | None) -> None:
''',
         '''def _same_database_form(source: dict) -> tuple[Connection | None, dict | None]:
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
'''),
        ('''    connection, spec = _connection_form("stg", presets(for_target=True), "DQ_STAGING_PASSWORD")
    _show_note(connection)
''',
         '''    same = st.radio("Where does the staging copy go?", [False, True], key=_init("fl_stg_same", False), horizontal=True,
                    format_func=lambda v: "The same database as the source (a new schema)" if v else "Another database")
    if flow["stg"] and bool(flow["stg"].get("same")) != bool(same):
        flow["stg"] = None
        _forget_from(flow, "selection")
    if same:
        connection, spec = _same_database_form(flow["src"])
    else:
        connection, spec = _connection_form("stg", presets(for_target=True), "DQ_STAGING_PASSWORD")
    _show_note(connection)
'''),
        ('''            flow["stg"] = {"conn": connection, "engine": engine, "spec": spec}
            _forget_from(flow, "selection")
''',
         '''            flow["stg"] = {"conn": connection, "engine": engine, "spec": spec, "same": bool(same)}
            _forget_from(flow, "selection")
'''),
        ('''    options = StageOptions(stage_schema=schema.strip())
    for why in options.problems():
        st.error(why)
    if st.button("Test that this login can write there", key="fl_stg_test", disabled=bool(options.problems())):
''',
         '''    options = StageOptions(stage_schema=schema.strip())
    for why in options.problems():
        st.error(why)
    wrong, careful = same_database_problems(flow["src"]["conn"], stg["conn"], options.stage_schema, meta)
    for why in wrong:
        st.error(why)
    for why in careful:
        st.warning(why)
    blocked = bool(options.problems()) or bool(wrong)
    if st.button("Test that this login can write there", key="fl_stg_test", disabled=blocked):
'''),
        ('''    if st.button("Preview the copy", key="fl_preview", disabled=bool(options.problems())):
''',
         '''    if st.button("Preview the copy", key="fl_preview", disabled=blocked):
'''),
        ('''    st.session_state["fl_wh_same"] = job.warehouse == SAME
''',
         '''    st.session_state["fl_wh_same"] = job.warehouse == SAME
    together = bool(job.source and job.staging and not job.source.get("preset") and not job.staging.get("preset")
                    and all(str(job.source.get(k, "")).strip().lower() == str(job.staging.get(k, "")).strip().lower()
                            for k in ("kind", "host", "database"))
                    and int(job.source.get("port") or 0) == int(job.staging.get("port") or 0))
    st.session_state["fl_stg_same"] = together
    if together:
        st.session_state["fl_stg_same_user"] = job.staging.get("user", "")
        st.session_state["fl_stg_same_env"] = job.staging.get("password_env", "")
'''),
    ],
    'src/flow/runner.py': [
        ('''from src.flow.fixes import fix_and_recheck
''',
         '''from src.flow.fixes import fix_and_recheck
from src.flow.same_db import is_same_database, same_database_problems
'''),
        ('''    options = job.stage_options()
    try:
        plans = plan_copy(source, job.selection, meta, options)
''',
         '''    options = job.stage_options()
    if is_same_database(source_conn, staging_conn):
        wrong, careful = same_database_problems(source_conn, staging_conn, options.stage_schema, meta)
        if wrong:
            return stop(s, wrong[0])
        for why in careful:
            note(s, "careful: " + why)
        note(s, f"staging is the source's own database, in the new schema {options.stage_schema}")
    try:
        plans = plan_copy(source, job.selection, meta, options)
'''),
    ],
}

EXPECTED = {
    "src/ui/page_flow.py": "5e8ee94e0eaed4555b10818d75a96950",
    "src/flow/runner.py": "0bd0991f95711bc9996c24c0afd5f3f6",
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
