"""Phase 14.1: the new guided page is added to the sidebar, as a preview, next to the older one.

Usage: python3 scripts/patch_phase14_guided.py       (from ~/dq-platform, on your computer; it needs only Python 3, no Docker)
Run it after you have written the three new files of Step 14.1 (src/flow/guided.py, src/ui/page_guided.py and
scripts/check_ui_guided.py).

It changes two files: src/ui/pages.py gets a PREVIEW list with the new page, and src/ui/app.py shows that list in the
sidebar, between "Guided" and "Advanced". The older guided page and the ten advanced pages are not touched. It
replaces a few exact pieces of text, then checks the result against a fingerprint. Run it twice and the second run
changes nothing ("already done").
"""
import hashlib
import sys

EDITS = {
    'src/ui/pages.py': [
        ('''from src.ui import (page_analytics, page_checks, page_connect, page_dashboard, page_fixes, page_jobs, page_run,
                    page_flow, page_save, page_stage, page_warehouse)
''',
         '''from src.ui import (page_analytics, page_checks, page_connect, page_dashboard, page_fixes, page_jobs, page_run,
                    page_flow, page_guided, page_save, page_stage, page_warehouse)
'''),
        ('''GUIDED = {"flow": ("Guided flow", page_flow.render)}
''',
         '''GUIDED = {"flow": ("Guided flow", page_flow.render)}

# The new seven-step guided page, shown beside the older one while it is being built.
PREVIEW = {"guided": ("New guided flow (preview)", page_guided.render)}
'''),
    ],
    'src/ui/app.py': [
        ('''from src.ui.pages import GUIDED, PAGES          # noqa: E402
''',
         '''from src.ui.pages import GUIDED, PAGES, PREVIEW  # noqa: E402
'''),
        ('''advanced = [st.Page(render, title=title, url_path=key) for key, (title, render) in PAGES.items()]
st.navigation({"Guided": guided, "Advanced: one tool at a time": advanced}).run()
''',
         '''preview = [st.Page(render, title=title, url_path=key) for key, (title, render) in PREVIEW.items()]
advanced = [st.Page(render, title=title, url_path=key) for key, (title, render) in PAGES.items()]
st.navigation({"Guided": guided, "Preview": preview, "Advanced: one tool at a time": advanced}).run()
'''),
    ],
}

EXPECTED = {
    "src/ui/pages.py": "9bbdea258f594002ac12ac72d74bab35",
    "src/ui/app.py": "544883a65f85b6d0c39ee1e62541abfc",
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
