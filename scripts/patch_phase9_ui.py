"""Phase 9: add the warehouse page to the sidebar, and make a new connection forget the preview of a move.

Usage: python3 scripts/patch_phase9_ui.py       (from ~/dq-platform, on your computer; it needs only Python 3, no Docker)

It changes two files that already exist (src/ui/pages.py and src/ui/state.py). For each file it replaces a few exact
pieces of text, then checks the result against a fingerprint. Run it twice and the second run changes nothing ("already done").
"""
import hashlib
import sys

EDITS = {
    "src/ui/pages.py": [
        ("from src.ui import page_analytics, page_checks, page_connect, page_dashboard, page_jobs, page_run, page_save\n",
         "from src.ui import (page_analytics, page_checks, page_connect, page_dashboard, page_jobs, page_run, page_save,\n"
         "                    page_warehouse)\n"),
        ('    "dashboard": ("7. Dashboard", page_dashboard.render),\n}',
         '    "dashboard": ("7. Dashboard", page_dashboard.render),\n'
         '    "warehouse": ("8. Warehouse", page_warehouse.render),\n}'),
    ],
    "src/ui/state.py": [
        ("    run_info       the RunInfo of the last run\n",
         "    run_info       the RunInfo of the last run\n"
         "    wh_target      the warehouse that is connected (page 8); it stays when the source changes\n"
         "    wh_plan        the preview of a move: what is clean and what is rejected\n"
         "    wh_result      the result of the last move, with the proof checks on the warehouse\n"),
        ('WORK_KEYS = ("suggestions", "ticked", "manual", "results", "ran_checks", "run_info", "excel", "ticks_version")',
         'WORK_KEYS = ("suggestions", "ticked", "manual", "results", "ran_checks", "run_info", "excel", "ticks_version",\n'
         '             "wh_plan", "wh_result")'),
    ],
}

EXPECTED = {
    "src/ui/pages.py": "048044f9620aad65599fdca0e1186808",
    "src/ui/state.py": "f58bf5fe2faa20502b2c6b5b00440d33",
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
