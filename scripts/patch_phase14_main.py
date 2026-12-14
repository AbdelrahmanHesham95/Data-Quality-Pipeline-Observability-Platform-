"""Phase 14.5: the seven-step guided flow is the only page in the sidebar.

Usage: python3 scripts/patch_phase14_main.py       (from ~/dq-platform, on your computer; it needs only Python 3, no Docker)
Run it after scripts/patch_phase14_menu.py.

The sidebar had two groups: "Start here" (the seven-step flow) and "Older pages (they still work)" (the older guided
page and the ten pages of before). Now the web page has one page, the seven-step flow, and no list of pages. The older
pages are not deleted: their code (src/ui/pages.py and the page_*.py files) stays in the project, because the new flow
uses some of their helpers and the tests and checkpoints still cover them. They are just not shown. The sidebar keeps a
title and two lines that say where the flow is connected. It changes one file, src/ui/app.py, by replacing exact pieces of
text, then checks the result against a fingerprint. Run it twice and the second run changes nothing ("already done").
"""
import hashlib
import sys

EDITS = {
    'src/ui/app.py': [
        ('''"""The web page. Start it with:  bash scripts/run_ui.sh   then open http://localhost:8501"""
''',
         '''"""The web page. Start it with:  bash scripts/run_ui.sh   then open http://localhost:8501

There is one page: the guided flow in seven steps (src/ui/page_guided.py). The older pages are still in the project
(src/ui/pages.py) but they are not shown."""
'''),
        ('''from src.ui import state                      # noqa: E402  (after set_page_config on purpose)
from src.ui.pages import GUIDED, PAGES, PREVIEW  # noqa: E402

with st.sidebar:
    st.header("Data Quality Tool")
    label = state.get("label")
    st.caption(f"Connected: {label}" if label else "Not connected yet")
    chosen = state.get("results")
    if chosen is not None:
        st.caption(f"Last run: {len(chosen)} checks")

start = [st.Page(render, title=title, url_path=key, default=True) for key, (title, render) in PREVIEW.items()]
older = [st.Page(render, title=title, url_path=key) for key, (title, render) in GUIDED.items()]
older += [st.Page(render, title=title, url_path=key) for key, (title, render) in PAGES.items()]
st.navigation({"Start here": start, "Older pages (they still work)": older}).run()
''',
         '''from src.ui.pages import PREVIEW  # noqa: E402  (after set_page_config on purpose)

flow = st.session_state.get("fl") or {}
with st.sidebar:
    st.header("Data Quality Tool")
    st.caption("Source: " + (flow["src"]["conn"].label if flow.get("src") else "not connected yet"))
    if flow.get("stg"):
        st.caption("Staging: " + flow["stg"]["conn"].label)

(key, (title, render)), = PREVIEW.items()
st.navigation([st.Page(render, title=title, url_path=key, default=True)]).run()
'''),
    ],
}

EXPECTED = {
    "src/ui/app.py": "7c00d3ae07373ccd58683b3b0d894d98",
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
