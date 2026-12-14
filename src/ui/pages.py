"""The pages, in the order they appear in the sidebar."""
from src.ui import (page_analytics, page_checks, page_connect, page_dashboard, page_fixes, page_jobs, page_run,
                    page_flow, page_guided, page_save, page_stage, page_warehouse)

PAGES = {
    "connect": ("1. Connect and scan", page_connect.render),
    "checks": ("2. Choose checks", page_checks.render),
    "run": ("3. Run", page_run.render),
    "save": ("4. Save and history", page_save.render),
    "jobs": ("5. Jobs", page_jobs.render),
    "analytics": ("6. Analytics", page_analytics.render),
    "dashboard": ("7. Dashboard", page_dashboard.render),
    "warehouse": ("8. Warehouse", page_warehouse.render),
    "fixes": ("9. Fix suggestions", page_fixes.render),
    "stage": ("10. Stage and move", page_stage.render),
}

# The guided page comes first in the sidebar. The pages above are the advanced ones, one tool at a time.
GUIDED = {"flow": ("Guided flow (older version)", page_flow.render)}

# The new seven-step guided page. It is the first page of the sidebar; the older pages stay under "Older pages".
PREVIEW = {"guided": ("Guided flow: 7 steps", page_guided.render)}
