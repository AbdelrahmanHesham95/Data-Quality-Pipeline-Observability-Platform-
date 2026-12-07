"""Phase 12: put the guided page first in the sidebar, and the older pages under "Advanced".

Usage: python3 scripts/patch_phase12_ui.py       (from ~/dq-platform, on your computer; it needs only Python 3, no Docker)

It changes two files that already exist (src/ui/pages.py and src/ui/app.py). For each file it replaces exact pieces of
text, then checks the result against a fingerprint. If a file is missing, or a piece of text is not there, it says so
in plain words and changes nothing in that file. Run it twice and the second run changes nothing ("already done").
"""
import hashlib
import sys

EDITS = {
    "src/ui/pages.py": [
        ("                    page_save, page_stage, page_warehouse)\n",
         "                    page_flow, page_save, page_stage, page_warehouse)\n"),
        ('    "stage": ("10. Stage and move", page_stage.render),\n}',
         '    "stage": ("10. Stage and move", page_stage.render),\n}\n\n'
         '# The guided page comes first in the sidebar. The pages above are the advanced ones, one tool at a time.\n'
         'GUIDED = {"flow": ("Guided flow", page_flow.render)}'),
    ],
    "src/ui/app.py": [
        ("from src.ui.pages import PAGES                 # noqa: E402\n",
         "from src.ui.pages import GUIDED, PAGES          # noqa: E402\n"),
        ("pages = [st.Page(render, title=title, url_path=key) for key, (title, render) in PAGES.items()]\n"
         "st.navigation(pages).run()",
         "guided = [st.Page(render, title=title, url_path=key, default=True) for key, (title, render) in GUIDED.items()]\n"
         "advanced = [st.Page(render, title=title, url_path=key) for key, (title, render) in PAGES.items()]\n"
         'st.navigation({"Guided": guided, "Advanced: one tool at a time": advanced}).run()'),
    ],
}

EXPECTED = {
    "src/ui/pages.py": "ae8885a1ae3067bc0abf4c22629b3c3a",
    "src/ui/app.py": "e8a4cb87f16efa761586e5b60d74746f",
}


def main() -> int:
    problems = 0
    for path, pairs in EDITS.items():
        try:
            with open(path, encoding="utf-8") as f:
                text = f.read()
        except OSError:
            print(f"PROBLEM {path}: this file is not here. Are you in the folder ~/dq-platform, and did you finish "
                  f"Phase 10 and Phase 11 first?")
            problems += 1
            continue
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
