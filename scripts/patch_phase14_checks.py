"""Phase 14.2: steps 4 (checks) and 5 (fixes) of the new guided page.

Usage: python3 scripts/patch_phase14_checks.py       (from ~/dq-platform, on your computer; it needs only Python 3, no Docker)
Run it after you have written the three new files of Step 14.2 (src/flow/guided_checks.py, src/ui/guided_checks.py and
scripts/check_ui_guided2.py).

It changes two files. src/ui/page_guided.py: steps 4 and 5 are no longer "built in the next parts", they open the new
code. scripts/check_ui_guided.py: its last-but-one line expected the old placeholder for step 4, and now expects the real
step. It replaces a few exact pieces of text, then checks the result against a fingerprint. Run it twice and the
second run changes nothing ("already done").
"""
import hashlib
import sys

EDITS = {
    'src/ui/page_guided.py': [
        ('''from src.ui import page_flow as old
''',
         '''from src.ui import guided_checks, page_flow as old
'''),
        ('''    {"1 Scan": _scan, "2 Where to": _where, "3 What": _what}.get(step, _later)(flow)
''',
         '''    pages = {"1 Scan": _scan, "2 Where to": _where, "3 What": _what,
             "4 Checks": lambda f: guided_checks.checks_step(f, _continue),
             "5 Fixes": lambda f: guided_checks.fixes_step(f, _continue)}
    pages.get(step, _later)(flow)
'''),
    ],
    'scripts/check_ui_guided.py': [
        ('''check("Continue opens step 4, which is not built yet and says so", at.radio[0].value == "4 Checks" and "next parts" in texts(at), texts(at))
''',
         '''check("Continue opens step 4, which suggests the checks by itself", at.radio[0].value == "4 Checks" and "Which checks should run" in texts(at), texts(at))
'''),
    ],
}

EXPECTED = {
    "src/ui/page_guided.py": "a6824c6e63e08c362713183bd7adbcc8",
    "scripts/check_ui_guided.py": "3373eddc6efffe73ddc158fe6ca64c67",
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
