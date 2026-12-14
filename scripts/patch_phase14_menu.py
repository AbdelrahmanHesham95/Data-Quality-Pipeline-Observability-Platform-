"""Phase 14.2b: the new seven-step page is the first page of the sidebar, and the old pages move under "Older pages".

Usage: python3 scripts/patch_phase14_menu.py       (from ~/dq-platform, on your computer; it needs only Python 3, no Docker)
Run it after scripts/patch_phase14_guided.py and scripts/patch_phase14_checks.py.

The sidebar was still the old one: the older guided page first, the new page under "Preview", then ten pages. Now the
sidebar has two groups. "Start here" holds the new page, and it is the page that opens. "Older pages (they still work)"
holds the older guided page and the ten pages of before. Nothing is deleted: the older pages are the engine's other way
in, and the checkpoints still test them. It changes three files (pages.py, app.py and page_guided.py) by replacing
exact pieces of text, then checks the result against a fingerprint. Run it twice and the second run changes nothing
("already done").
"""
import hashlib
import sys

EDITS = {
    'src/ui/pages.py': [
        ('''GUIDED = {"flow": ("Guided flow", page_flow.render)}
''',
         '''GUIDED = {"flow": ("Guided flow (older version)", page_flow.render)}
'''),
        ('''# The new seven-step guided page, shown beside the older one while it is being built.
PREVIEW = {"guided": ("New guided flow (preview)", page_guided.render)}
''',
         '''# The new seven-step guided page. It is the first page of the sidebar; the older pages stay under "Older pages".
PREVIEW = {"guided": ("Guided flow: 7 steps", page_guided.render)}
'''),
    ],
    'src/ui/app.py': [
        ('''guided = [st.Page(render, title=title, url_path=key, default=True) for key, (title, render) in GUIDED.items()]
preview = [st.Page(render, title=title, url_path=key) for key, (title, render) in PREVIEW.items()]
advanced = [st.Page(render, title=title, url_path=key) for key, (title, render) in PAGES.items()]
st.navigation({"Guided": guided, "Preview": preview, "Advanced: one tool at a time": advanced}).run()
''',
         '''start = [st.Page(render, title=title, url_path=key, default=True) for key, (title, render) in PREVIEW.items()]
older = [st.Page(render, title=title, url_path=key) for key, (title, render) in GUIDED.items()]
older += [st.Page(render, title=title, url_path=key) for key, (title, render) in PAGES.items()]
st.navigation({"Start here": start, "Older pages (they still work)": older}).run()
'''),
    ],
    'src/ui/page_guided.py': [
        ('''    st.info("This step is built in the next parts. Until then the older guided page in the sidebar does it.")
''',
         '''    st.info("This step is built in the next parts. Until then the older guided page (under Older pages) does it.")
'''),
    ],
}

EXPECTED = {
    "src/ui/pages.py": "6fd3dc88723f4bbff327bf405e69b82a",
    "src/ui/app.py": "27950111afa800cd8f5a8533e3437b94",
    "src/ui/page_guided.py": "facecd275e8def56aa97b5b148312c93",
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
