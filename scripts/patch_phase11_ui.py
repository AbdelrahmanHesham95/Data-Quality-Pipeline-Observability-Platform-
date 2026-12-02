"""Phase 11: add the page "10. Stage and move" to the sidebar.

Usage: python3 scripts/patch_phase11_ui.py       (from ~/dq-platform, on your computer; it needs only Python 3, no Docker)

It changes two files that already exist (src/ui/pages.py, and one line of the test of page 9, which assumed that
page was the last one). For each file it replaces exact pieces of text, then checks the result against a
fingerprint. Run it twice and the second run changes nothing ("already done").
"""
import hashlib
import sys

EDITS = {
    "src/ui/pages.py": [
        ("                    page_save, page_warehouse)\n",
         "                    page_save, page_stage, page_warehouse)\n"),
        ('    "fixes": ("9. Fix suggestions", page_fixes.render),\n}',
         '    "fixes": ("9. Fix suggestions", page_fixes.render),\n'
         '    "stage": ("10. Stage and move", page_stage.render),\n}'),
    ],
    "scripts/check_ui_fixes.py": [
        ('list(PAGES)[-1] == "fixes"', 'list(PAGES)[8] == "fixes"'),
    ],
}

EXPECTED = {
    "src/ui/pages.py": "d72ac5d65a5182f3a00de4584ce07845",
    "scripts/check_ui_fixes.py": "5c2643e49ae8067694704347d9bd2d65",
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
