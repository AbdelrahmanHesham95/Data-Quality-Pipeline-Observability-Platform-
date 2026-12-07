"""Phase 13.2: fix what the checks found, inside the guided flow.

Usage: python3 scripts/patch_phase13_fixes.py       (from ~/dq-platform, on your computer; it needs only Python 3, no Docker)

It changes three files: src/flow/job.py (a job file can hold "fixes"), src/flow/runner.py (a job applies its fixes to
the staging copy and checks again) and src/ui/page_flow.py (the panel "Fix what failed" under the results of step 5).
For each file it replaces a few exact pieces of text, then checks the result against a fingerprint. Run it twice and
the second run changes nothing ("already done"). The new file src/flow/fixes.py must exist first.
"""
import hashlib
import sys

EDITS = {
    'src/flow/job.py': [
        ('''from src.flow.connections import Connection, preset
''',
         '''from src.flow.connections import Connection, preset
from src.flow.fixes import FixChoice
'''),
        ('''    transforms: dict[str, TableTransform] = field(default_factory=dict)
    move: dict =''',
         '''    transforms: dict[str, TableTransform] = field(default_factory=dict)
    fixes: list[FixChoice] = field(default_factory=list)          # one fix per failing check, made on the staging copy
    move: dict ='''),
        ('''                found.append(f"transforms: {name} is not one of the selected tables")
        return found
''',
         '''                found.append(f"transforms: {name} is not one of the selected tables")
        found += self._fix_problems(ids)
        return found

    def _fix_problems(self, check_ids: list[str]) -> list[str]:
        found, seen = [], set()
        for fix in self.fixes:
            if fix.check not in check_ids:
                found.append(f"fixes: {fix.check} is not one of the checks")
            if fix.check in seen:
                found.append(f"fixes: {fix.check} has more than one fix (choose one)")
            seen.add(fix.check)
            if fix.option == "set_value" and fix.value in (None, ""):
                found.append(f"fixes: {fix.check}: 'set_value' needs a value")
        return found
'''),
        ('''        data["move"] = self.move
        header =''',
         '''        if self.fixes:
            data["fixes"] = [f.to_dict() for f in self.fixes]
        data["move"] = self.move
        header ='''),
        ('''        job.move = {**Job().move, **(data.get("move") or {})}
''',
         '''        try:
            job.fixes = [FixChoice.from_dict(f) for f in (data.get("fixes") or [])]
        except ValueError as exc:
            errors.append("fixes: " + str(exc))
        job.move = {**Job().move, **(data.get("move") or {})}
'''),
    ],
    'src/flow/runner.py': [
        ('''from src.flow.check_forms import run_flow_checks
''',
         '''from src.flow.check_forms import run_flow_checks
from src.flow.fixes import fix_and_recheck
'''),
        ('''    results_, left_out, _ = run_flow_checks(staging, checks, staged)
    failing = [r for r in results_ if r.status == "fail"]
''',
         '''    first = run_flow_checks(staging, checks, staged)
    results_, left_out, _ = first
    fixes = [f for f in job.fixes if f.check in {c.id for c in checks}]
    if fixes and any(r.status == "fail" for r in results_):
        before = sum(r.status == "fail" for r in results_)
        try:
            results_, left_out, _, fix_rows = fix_and_recheck(staging, checks, staged, first, fixes,
                                                              job.selection.narrow(meta))
        except Exception as exc:
            return stop(s, "the fixes could not be made: " + str(exc)[:300])
        report.tables["fixes"] = fix_rows
        note(s, f"{before} checks found problems; {len(fix_rows)} fixes were tried on the staging copy and the checks ran again")
        for row in fix_rows:
            note(s, f"fix for {row['check']}: {row['fix']}: {row['status']}, {row['rows changed']} rows changed"
                    + (f"  ({row['note']})" if row["note"] else ""))
        if any(row["status"] == "failed" for row in fix_rows):
            s.ok, report.ok = False, False
    failing = [r for r in results_ if r.status == "fail"]
'''),
    ],
    'src/ui/page_flow.py': [
        ('''from src.flow.checkpick import apply_column_rows, column_rows, profile_staged, set_ticks, suggestions_for
''',
         '''from src.flow.checkpick import apply_column_rows, column_rows, profile_staged, set_ticks, suggestions_for
from src.flow.fixes import FixChoice, fix_and_recheck, fix_suggestions, preview_fix
'''),
        ('''"small": None, "suggestions": None, "ticked": {}, "manual": [], "check_run": None, "transforms": {},
        "wh": None,''',
         '''"small": None, "suggestions": None, "ticked": {}, "manual": [], "check_run": None, "transforms": {},
        "fixes": [], "fix_run": None, "wh": None,'''),
        ('''        kept = (flow["sel"], flow["manual"], flow["transforms"]) if flow.get("job_loaded") else None   # an opened job stays
        flow.update(meta=None, sel=Selection(), plans=None, copied=None, staged={}, small=None, suggestions=None,
                    ticked={}, manual=[], check_run=None, transforms={}, move_plan=None, move_done=None)
        if kept:
            flow["sel"], flow["manual"], flow["transforms"] = kept
    elif step == "selection":
        flow.update(plans=None, copied=None, staged={}, small=None, suggestions=None, ticked={}, check_run=None,
                    transforms={}, move_plan=None, move_done=None)
    elif step == "copy":
        flow.update(small=None, suggestions=None, ticked={}, check_run=None, move_plan=None, move_done=None)
''',
         '''        kept = (flow["sel"], flow["manual"], flow["transforms"], flow.get("fixes", [])) if flow.get("job_loaded") else None   # an opened job stays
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
'''),
        ('''    flow["transforms"] = dict(job.transforms)
    flow["job_loaded"] = job
''',
         '''    flow["transforms"] = dict(job.transforms)
    flow["fixes"] = list(job.fixes)
    flow["job_loaded"] = job
'''),
        ('''            results, left_out, _ = run_flow_checks(stg["engine"], checks, flow["staged"], progress)
            flow["check_run"] = {"results": results, "left_out": left_out}
            _forget_from(flow, "checks")
''',
         '''            results, left_out, ran = run_flow_checks(stg["engine"], checks, flow["staged"], progress)
            flow["check_run"] = {"results": results, "left_out": left_out, "ran": ran}
            flow["fix_run"] = None
            _forget_from(flow, "checks")
'''),
        ('''            with st.expander(f"{len(run['left_out'])} checks were not run on staging"):
                st.dataframe([{"check": c_, "why": w} for c_, w in run["left_out"]], hide_index=True)
    _nav("5 Check")
''',
         '''            with st.expander(f"{len(run['left_out'])} checks were not run on staging"):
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
'''),
        ('''              selection=flow["sel"], checks=selected_checks(flow["suggestions"] or [], flow["ticked"], flow["manual"]),
              transforms={n: t for n, t in flow["transforms"].items() if not t.empty}, move=options["move"])
    return job
''',
         '''              selection=flow["sel"], checks=selected_checks(flow["suggestions"] or [], flow["ticked"], flow["manual"]),
              transforms={n: t for n, t in flow["transforms"].items() if not t.empty}, move=options["move"])
    ids = {c.id for c in job.checks}
    job.fixes = [f for f in flow.get("fixes", []) if f.check in ids]
    return job
'''),
    ],
}

EXPECTED = {
    "src/flow/job.py": "e03c55f0c3baa49097b87e2c3a3e76ff",
    "src/flow/runner.py": "3d73e0919a4b9ae6440604dbbe743a8c",
    "src/ui/page_flow.py": "42f8360c20cf6d8b2657ff29d83b90af",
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
