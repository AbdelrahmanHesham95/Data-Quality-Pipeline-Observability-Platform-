"""What happened the last time each job ran, read from the places its results are saved.

A run belongs to a job because the runner writes the job's name into the run
(the "pack_name" of the saved run). Runs made on page 3 are called web_ui.
"""
from __future__ import annotations

import os

from sqlalchemy.engine import Engine

from src.results.locations import build_store, parse_location
from src.results.store import ResultStore


def stores_for_reading(specs: list[str], checked_engine: Engine | None = None) -> tuple[dict[str, ResultStore], list[str]]:
    """Open the places named in `specs` for reading. Returns (stores by label, what could not be opened).

    'checked' needs the engine of the checked database (the read-only login is enough: it can read the dq tables).
    A place that cannot be opened is reported; it never stops the others."""
    stores, problems = {}, []
    for spec in dict.fromkeys(specs):
        try:
            if spec == "checked" and checked_engine is None:
                problems.append("checked: connect to the database on page 1 to read this place")
                continue
            if spec == "local" and not os.environ.get("OPS_DSN"):
                problems.append("local: the tool's own database is not set up in this container")
                continue
            location = parse_location(spec)
            stores[location.label] = build_store(location, checked_engine=checked_engine)
        except Exception as exc:
            problems.append(f"{spec}: {exc}")
    return stores, problems


def latest_runs(stores: dict[str, ResultStore], limit: int = 200) -> dict[str, dict]:
    """{job name: its newest saved run, plus the place it was found in}.

    A place that is empty or cannot be read is skipped: no history is not an error."""
    newest: dict[str, dict] = {}
    for label, store in stores.items():
        try:
            runs = store.list_runs(limit)
        except Exception:
            continue
        for run in runs:
            name = run.get("pack_name") or ""
            if name and (name not in newest or str(run["started_at"]) > str(newest[name]["started_at"])):
                newest[name] = dict(run, place=label)
    return newest


def run_status(run: dict | None) -> str:
    """'NEVER RUN', 'PASS' or 'FAIL' (a check that could not run counts as FAIL)."""
    if run is None:
        return "NEVER RUN"
    return "FAIL" if run["checks_failed"] or run["checks_error"] else "PASS"
