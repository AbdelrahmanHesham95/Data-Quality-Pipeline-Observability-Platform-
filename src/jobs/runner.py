"""Run one saved job: connect, run its checks, save the results.

    outcome = run_job(job)           # raises JobError when the run could not happen
    outcome.status                   # "pass" or "fail"

Two different kinds of bad news, kept apart on purpose:
  - checks that FAIL are a normal result: the run happened and found bad data
    (status "fail", exit code 1)
  - a JobError means the run itself could not happen: no connection, every
    check crashed, or the results could not be saved anywhere (exit code 2)
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field, replace

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine

from src.checks.runner import CheckResult, run_checks, summarize
from src.inspector.scan import scan
from src.jobs.definition import JobDef, validate_job
from src.results.locations import build_store, parse_location, save_everywhere
from src.results.masking import default_policy, mask_sample
from src.results.store import ResultStore, RunInfo
from src.ui.connection import build_engine, friendly_error, settings_from_environment, test_connection

EXIT_PASS, EXIT_FAIL, EXIT_ERROR = 0, 1, 2


class JobError(RuntimeError):
    """The job could not run (not: the data is bad). The message is in plain words."""


@dataclass
class JobOutcome:
    job: str
    status: str                                   # "pass" or "fail"
    run: RunInfo
    results: list[CheckResult]
    summary: dict
    saved: dict[str, str] = field(default_factory=dict)      # place label -> "" (saved) or the reason it was not

    @property
    def exit_code(self) -> int:
        return EXIT_PASS if self.status == "pass" else EXIT_FAIL


def open_connection(job: JobDef) -> tuple[Engine, Engine | None, str]:
    """(engine to check, engine that may write results to the checked database or None, database name)."""
    if job.connection == "demo":
        try:
            reader = settings_from_environment()
        except ValueError as exc:
            raise JobError(str(exc)) from None
        engine = build_engine(reader)
        try:
            writer = build_engine(settings_from_environment(writer=True))
        except ValueError:                        # the write login is optional
            writer = None
        return engine, writer, reader.database
    name = job.connection[4:]
    url = os.environ.get(name)
    if not url:
        raise JobError(f"the environment variable {name} (the connection URL of this job) is not set")
    engine = create_engine(url, pool_pre_ping=True)
    return engine, None, engine.url.database or name


def _with_tolerance(checks, percent: float):
    return [replace(c, threshold_pct=float(percent)) if c.threshold_pct == 0 and percent else c for c in checks]


def run_job(job: JobDef, engine: Engine | None = None, writer_engine: Engine | None = None,
            stores: dict[str, ResultStore] | None = None, database_name: str | None = None,
            progress=None) -> JobOutcome:
    """Run the job. Pass engine/stores yourself in tests; leave them out to use the job's own settings."""
    problems = validate_job(job)
    if problems:
        raise JobError("the job is not valid: " + "; ".join(problems))
    if not job.enabled:
        raise JobError(f"the job '{job.name}' is switched off (enabled: false)")

    if engine is None:
        engine, writer_engine, database_name = open_connection(job)
    database_name = database_name or engine.url.database or "database"
    ok, why = test_connection(engine)
    if not ok:
        raise JobError(f"cannot connect to the database: {why}")

    run = RunInfo(database_name=database_name, dialect=engine.dialect.name, pack_name=job.name)
    checks = _with_tolerance(job.checks, job.tolerance_pct)
    meta = None
    if any(c.type == "column_type" and c.enabled for c in checks):
        try:
            meta = scan(engine, database_name)    # only column_type checks need to know the column types
        except Exception as exc:
            raise JobError(f"could not read the table layout: {friendly_error(exc)}") from None
    results = run_checks(engine, checks, meta, progress=progress)

    ran = [r for r in results if r.status != "skipped"]
    if ran and all(r.status == "error" for r in ran):
        raise JobError("every check failed to run, so the database is probably unreachable or changed: "
                       + ran[0].error)

    saved = {}
    if stores is None:
        stores = {}
        policy = default_policy()
        for spec in job.results:
            try:
                location = parse_location(spec)
                stores[location.label] = build_store(location, checked_engine=writer_engine,
                                                     sample_filter=mask_sample(policy))
            except Exception as exc:
                saved[spec] = str(exc)
    saved.update(save_everywhere(stores, run, results))
    if not any(problem == "" for problem in saved.values()):
        raise JobError("the results could not be saved anywhere: "
                       + "; ".join(f"{k}: {v}" for k, v in saved.items()))

    summary = summarize(results)
    status = "pass" if summary["fail"] == 0 and summary["error"] == 0 else "fail"
    return JobOutcome(job.name, status, run, results, summary, saved)
