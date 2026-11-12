"""A job is a saved set of checks plus how, when and where to run it.

One YAML file per job, in the jobs/ folder. For example jobs/bankdemo_daily.yml:

    job: bankdemo_daily
    description: Every planted defect in BankDemo
    connection: demo             # demo = this project's BankDemo settings, or env:NAME
    results: [checked, local]    # where to save: checked, local, or env:NAME
    tolerance_pct: 0
    checks:
      - id: null_email
        type: not_null
        ...

Jobs are run by hand (from page 5 of the web page, or with scripts/run_job.py).
Scheduling is not part of this version.

A job file never holds a password. It only NAMES where the secret is kept:
"demo" means the settings in the container's environment (the .env file) and
"env:NAME" means an environment variable that holds a connection URL.
Files are safe to keep in Git.
"""
from __future__ import annotations

import os
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from src.checks.definition import CheckConfigError, CheckDef, parse_checks

JOBS_FOLDER = "jobs"
NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,59}$")
ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
KNOWN_KEYS = {"job", "description", "connection", "results", "tolerance_pct", "enabled", "checks"}


class JobConfigError(ValueError):
    """A job file has mistakes. The message lists all of them, one per line."""


@dataclass
class JobDef:
    name: str
    checks: list[CheckDef]
    description: str = ""
    connection: str = "demo"                   # "demo" or "env:NAME"
    results: list[str] = field(default_factory=lambda: ["checked"])
    tolerance_pct: float = 0.0                 # failing share tolerated by checks that set none
    enabled: bool = True


def validate_job(job: JobDef) -> list[str]:
    """Every problem with a job, in plain words. An empty list means the job is fine."""
    problems = []
    if not NAME_RE.match(job.name or ""):
        problems.append("the job name must start with a lowercase letter and use only lowercase letters, "
                        "digits and underscores (at most 60 characters)")
    if not job.checks:
        problems.append("the job has no checks")
    elif not any(c.enabled for c in job.checks):
        problems.append("every check in the job is switched off")
    demo = job.connection == "demo"
    if not demo and not (job.connection.startswith("env:") and ENV_NAME_RE.match(job.connection[4:])):
        problems.append("connection must be 'demo' or 'env:NAME' (the name of an environment variable "
                        "that holds the connection URL)")
    if not job.results:
        problems.append("results must name at least one place to save to, otherwise the run leaves no history")
    for place in job.results:
        if place == "local":
            continue
        if place == "checked":
            if not demo:
                problems.append("results 'checked' needs connection 'demo' (it uses the demo write login); "
                                "use 'local' or 'env:NAME' instead")
        elif place.startswith("env:") and ENV_NAME_RE.match(place[4:]):
            continue
        elif place.startswith("url:"):
            problems.append("a result place may not be written as url:... because that would put a password "
                            "in the file; put the URL in an environment variable and write env:NAME")
        else:
            problems.append(f"unknown result place '{place}'; use checked, local or env:NAME")
    if not 0 <= job.tolerance_pct <= 100:
        problems.append("tolerance_pct must be between 0 and 100")
    return problems


# ---- reading --------------------------------------------------------------------------

def parse_job(data: dict) -> JobDef:
    """Turn the content of a job file (already read from YAML) into a JobDef."""
    if not isinstance(data, dict):
        raise JobConfigError("the file must be a block of key: value lines")
    problems = []
    unknown = sorted(set(data) - KNOWN_KEYS)
    if unknown:
        problems.append(f"unknown setting(s): {', '.join(map(str, unknown))}")
    try:
        checks = parse_checks({"checks": data.get("checks")})
    except CheckConfigError as exc:
        checks = []
        problems += str(exc).splitlines()
    results = data.get("results", ["checked"])
    if isinstance(results, str):
        results = [results]
    try:
        job = JobDef(
            name=str(data.get("job", "")), checks=checks, description=str(data.get("description") or ""),
            connection=str(data.get("connection") or "demo"),
            results=[str(r) for r in (results or [])], tolerance_pct=float(data.get("tolerance_pct", 0)),
            enabled=bool(data.get("enabled", True)))
    except (TypeError, ValueError):
        raise JobConfigError("\n".join(problems + ["tolerance_pct must be a number"])) from None
    problems += validate_job(job)
    if problems:
        raise JobConfigError("\n".join(dict.fromkeys(problems)))
    return job


def load_job(path: str | Path) -> JobDef:
    path = Path(path)
    try:
        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except yaml.YAMLError as exc:
        raise JobConfigError(f"the file is not valid YAML: {str(exc).splitlines()[0]}") from exc
    job = parse_job(data)
    if job.name != path.stem:
        raise JobConfigError(f"the job is called '{job.name}' but the file is called '{path.name}'; "
                             f"they must match ({job.name}.yml)")
    return job


def load_jobs(folder: str | Path = JOBS_FOLDER) -> tuple[list[JobDef], dict[str, str]]:
    """Read every *.yml in the folder. Returns (jobs, {file name: problems}).

    A broken file is reported and skipped: it never stops the other jobs."""
    jobs, errors = [], {}
    folder = Path(folder)
    for path in sorted(folder.glob("*.yml")) if folder.is_dir() else []:
        try:
            jobs.append(load_job(path))
        except (JobConfigError, OSError) as exc:
            errors[path.name] = str(exc)
    return jobs, errors


# ---- writing --------------------------------------------------------------------------

def _check_dict(check: CheckDef) -> dict:
    body = {"id": check.id, "type": check.type}
    if check.table:
        body["table"] = check.table
    if check.columns:
        body["columns"] = list(check.columns)
    if check.params:
        body["params"] = dict(check.params)
    body["severity"] = check.severity
    if check.threshold_pct:
        body["threshold_pct"] = check.threshold_pct
    if check.description:
        body["description"] = check.description
    if not check.enabled:
        body["enabled"] = False
    return body


def job_to_yaml(job: JobDef) -> str:
    """The job as text that load_job() reads back unchanged."""
    head = {"job": job.name}
    if job.description:
        head["description"] = job.description
    head.update(connection=job.connection, results=list(job.results),
                tolerance_pct=job.tolerance_pct, enabled=job.enabled)
    dump = dict(width=10000, allow_unicode=True, sort_keys=False)
    text = yaml.safe_dump(head, default_flow_style=None, **dump)
    body = yaml.safe_dump({"checks": [_check_dict(c) for c in job.checks]}, default_flow_style=None, **dump)
    return ("# A saved job. Safe to keep in Git: logins are never written in this file.\n" + text + "\n" + body)


def save_job(job: JobDef, folder: str | Path = JOBS_FOLDER) -> Path:
    """Write jobs/<name>.yml. Refuses a job with problems. The old file is replaced all at once."""
    problems = validate_job(job)
    if problems:
        raise JobConfigError("\n".join(problems))
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{job.name}.yml"
    handle, temp = tempfile.mkstemp(dir=folder, suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as f:
            f.write(job_to_yaml(job))
        os.replace(temp, target)
    finally:
        if os.path.exists(temp):
            os.remove(temp)
    return target
