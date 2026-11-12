"""The four pages, in the order they appear in the sidebar."""
from src.ui import page_checks, page_connect, page_run, page_save

PAGES = {
    "connect": ("1. Connect and scan", page_connect.render),
    "checks": ("2. Choose checks", page_checks.render),
    "run": ("3. Run", page_run.render),
    "save": ("4. Save and history", page_save.render),
}
