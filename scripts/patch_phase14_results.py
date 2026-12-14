"""Phase 14.4: step 7 of the new page, "What this run did", and the last placeholder is gone.

Usage: python3 scripts/patch_phase14_results.py       (from ~/dq-platform, on your computer; it needs only Python 3, no Docker)
Run it after scripts/patch_phase14_move.py, and after the two new files of this step are written (src/flow/guided_results.py
and src/ui/guided_results.py).

It changes two files by replacing exact pieces of text, then checks the result against a fingerprint. In
src/ui/guided_move.py the result of a move now also keeps the options and the warehouse connection, so step 7 can read the
load log. In src/ui/page_guided.py the step "7 Results" opens the new page, the "built in the next parts" text and its
function are removed, and the top comment says what the page is now. Run it twice and the second run changes nothing
("already done").
"""
import hashlib
import sys

EDITS = {
    'src/ui/guided_move.py': [
        ('''        flow["move_done"] = {"results": results, "proof": proof, "label": wh_conn.label}
''',
         '''        flow["move_done"] = {"results": results, "proof": proof, "label": wh_conn.label, "options": options,
                             "engine": wh_engine}
'''),
    ],
    'src/ui/page_guided.py': [
        ('''This part has steps 1 to 3: scan the source, say where the staging copy goes (the same database or another one),
and choose what to copy (tables, then the columns of each table, with the sensitive ones hidden) and copy it.
Steps 4 to 7 follow in the next parts. The state is the same as the older guided page (st.session_state["fl"]), so
both pages can be used on the same work. The rules are in src/flow/guided.py, the engine in src/flow/.
''',
         '''Scan the source, say where the staging copy goes (the same database or another one), choose what to copy and copy it,
run the checks, fix what failed, move the clean data into the warehouse under the names you choose, and read what the
run did. The state is the same as the older guided page (st.session_state["fl"]), so both pages can be used on the same
work. Steps 4 to 7 are in src/ui/guided_checks.py, guided_move.py and guided_results.py. The rules are in
src/flow/guided*.py, the engine in src/flow/.
'''),
        ('''from src.ui import guided_checks, guided_move, page_flow as old
''',
         '''from src.ui import guided_checks, guided_move, guided_results, page_flow as old
'''),
        ('''             "6 Move": lambda f: guided_move.move_step(f, _continue)}
    pages.get(step, _later)(flow)
''',
         '''             "6 Move": lambda f: guided_move.move_step(f, _continue),
             "7 Results": guided_results.results_step}
    pages[step](flow)
'''),
        ('''def _later(flow: dict) -> None:
    st.info("This step is built in the next parts. Until then the older guided page (under Older pages) does it.")


''',
         ''),
    ],
}

EXPECTED = {
    "src/ui/guided_move.py": "8b617df7816dde5470a63fb2ef0c6639",
    "src/ui/page_guided.py": "1c8579ac377e7fa8f64defc04f367d11",
}


def main() -> int:
    problems = 0
    for path, pairs in EDITS.items():
        with open(path, encoding="utf-8") as f:
            text = f.read()
        changed = False
        for old, new in pairs:
            if new and new in text:
                continue                                  # this piece is already done
            if not new and old not in text:
                continue                                  # this piece is already gone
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
