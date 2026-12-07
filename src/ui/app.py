"""The web page. Start it with:  bash scripts/run_ui.sh   then open http://localhost:8501"""
import streamlit as st

st.set_page_config(page_title="Data Quality Tool", layout="wide")

from src.ui import state                      # noqa: E402  (after set_page_config on purpose)
from src.ui.pages import GUIDED, PAGES          # noqa: E402

with st.sidebar:
    st.header("Data Quality Tool")
    label = state.get("label")
    st.caption(f"Connected: {label}" if label else "Not connected yet")
    chosen = state.get("results")
    if chosen is not None:
        st.caption(f"Last run: {len(chosen)} checks")

guided = [st.Page(render, title=title, url_path=key, default=True) for key, (title, render) in GUIDED.items()]
advanced = [st.Page(render, title=title, url_path=key) for key, (title, render) in PAGES.items()]
st.navigation({"Guided": guided, "Advanced: one tool at a time": advanced}).run()
