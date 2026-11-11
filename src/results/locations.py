"""Where results are saved. Three kinds of place, one way to use them.

    checked   the "dq" schema inside the database that was checked
              (written by the dq_writer login, which may only touch dq)
    local     the tool's own Postgres (the OPS_DSN setting)
    url       any other database, given as a SQLAlchemy URL or an environment
              variable that holds one: "url:postgresql://user:pw@host/db"
              or "env:MY_RESULTS_URL"

All three are just a ResultStore with a different engine, so a run can be
saved to several places at once. A place that fails never stops the others.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine, make_url

from src.checks.runner import CheckResult
from src.results.store import ResultStore, RunInfo, SampleFilter, _now

CHOICES = "checked, local, url:<sqlalchemy url>, env:<variable name>"


@dataclass
class ResultLocation:
    kind: str                       # "checked", "local" or "url"
    url: str = ""                   # for kind "url"
    schema: str | None = None
    label: str = ""                 # what to show people (never contains a password)

    def __post_init__(self):
        if not self.label:
            self.label = (self.kind if self.kind != "url"
                          else make_url(self.url).render_as_string(hide_password=True))


def parse_location(spec: str) -> ResultLocation:
    """Turn 'checked', 'local', 'url:...' or 'env:NAME' into a ResultLocation."""
    spec = spec.strip()
    if spec == "checked":
        return ResultLocation("checked", schema="dq")
    if spec == "local":
        return ResultLocation("local", schema="dq")
    if spec.startswith("url:") and len(spec) > 4:
        return ResultLocation("url", url=spec[4:])
    if spec.startswith("env:") and len(spec) > 4:
        name = spec[4:]
        if not os.environ.get(name):
            raise ValueError(f"environment variable {name} is not set")
        return ResultLocation("url", url=os.environ[name], label=f"env:{name}")
    raise ValueError(f"unknown result location '{spec}'. Choose from: {CHOICES}")


def build_store(location: ResultLocation, checked_engine: Engine | None = None,
                sample_filter: SampleFilter | None = None, max_sample_rows: int = 100) -> ResultStore:
    """Build the store for one location. Nothing is created until store.create()."""
    if location.kind == "checked":
        if checked_engine is None:
            raise ValueError("the 'checked' location needs the engine of the checked database "
                             "(the login that may write to its dq schema)")
        engine = checked_engine
    elif location.kind == "local":
        if not os.environ.get("OPS_DSN"):
            raise ValueError("environment variable OPS_DSN is not set")
        engine = create_engine(os.environ["OPS_DSN"], pool_pre_ping=True)
    elif location.kind == "url":
        engine = create_engine(location.url, pool_pre_ping=True)
    else:
        raise ValueError(f"unknown location kind '{location.kind}'")
    return ResultStore(engine, schema=location.schema, max_sample_rows=max_sample_rows,
                       sample_filter=sample_filter)


def save_everywhere(stores: dict[str, ResultStore], run: RunInfo,
                    results: list[CheckResult]) -> dict[str, str]:
    """Save the same run to every store. Returns {label: ""} when saved, or the error text.

    Each place is saved in its own transaction, so one broken place never
    stops the others and never leaves half a run behind.
    """
    run.finished_at = run.finished_at or _now()          # the same finish time everywhere
    outcome = {}
    for label, store in stores.items():
        try:
            store.create()
            store.save(run, results)
            outcome[label] = ""
        except Exception as exc:
            outcome[label] = " ".join(str(getattr(exc, "orig", exc)).split())[:300]
    return outcome
