"""The web page. Start it with:  bash scripts/run_ui.sh   then open http://localhost:8501

There is one page: the guided flow in seven steps (src/ui/page_guided.py). The older pages are still in the project
(src/ui/pages.py) but they are not shown."""
import streamlit as st

st.set_page_config(page_title="Data Quality Tool", layout="wide")

from src.ui.pages import PREVIEW  # noqa: E402  (after set_page_config on purpose)

flow = st.session_state.get("fl") or {}
with st.sidebar:
    st.header("Data Quality Tool")
    st.caption("Source: " + (flow["src"]["conn"].label if flow.get("src") else "not connected yet"))
    if flow.get("stg"):
        st.caption("Staging: " + flow["stg"]["conn"].label)

(key, (title, render)), = PREVIEW.items()
st.navigation([st.Page(render, title=title, url_path=key, default=True)]).run()
