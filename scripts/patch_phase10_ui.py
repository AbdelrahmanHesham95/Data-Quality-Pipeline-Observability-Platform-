"""Phase 10: add the fix-suggestions page to the sidebar.

Usage: python3 scripts/patch_phase10_ui.py       (from ~/dq-platform, on your computer; it needs only Python 3, no Docker)

It changes one file that already exists (src/ui/pages.py): it replaces two exact pieces of text, then checks the
result against a fingerprint. Run it twice and the second run changes nothing ("already done").
"""
import hashlib
import sys

EDITS = {
    "src/ui/pages.py": [
        ("from src.ui import (page_analytics, page_checks, page_connect, page_dashboard, page_jobs, page_run, page_save,\n"
         "                    page_warehouse)\n",
         "from src.ui import (page_analytics, page_checks, page_connect, page_dashboard, page_fixes, page_jobs, page_run,\n"
         "                    page_save, page_warehouse)\n"),
        ('    "warehouse": ("8. Warehouse", page_warehouse.render),\n}',
         '    "warehouse": ("8. Warehouse", page_warehouse.render),\n'
         '    "fixes": ("9. Fix suggestions", page_fixes.render),\n}'),
    ],
}

EXPECTED = {
    "src/ui/pages.py": "d4ec0a2b19254308bbe4b4971f0c8528",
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
