"""Run a saved job of the guided flow without the page: connect, scan, copy to staging, check, move, prove.

Usage: python -m scripts.run_flow my_job.yml              run the job
       python -m scripts.run_flow my_job.yml --dry-run    read and count, write nothing
       python -m scripts.run_flow --example               print an example job file (BankDemo, SQL Server to the local warehouse)

The job file holds no password. Each connection names the setting that holds its password (password_env), or a login
the container already knows (preset). Make the password available for the run, for example:

       DQ_SOURCE_PASSWORD='...' python -m scripts.run_flow my_job.yml

The exit code is 0 when the job is done and 1 when it is not, so a scheduler (cron, Airflow) can tell.
"""
from __future__ import annotations

import sys

from src.checks.definition import load_checks
from src.flow.job import Job, JobError
from src.flow.runner import run_job
from src.staging.transform import load_transforms

PACK = "src/checks/packs/bankdemo.yml"
TRANSFORMS = "src/staging/packs/bankdemo_transforms.yml"


def example_job() -> Job:
    """BankDemo from the lab SQL Server into the local warehouse, with hidden columns and the example changes."""
    job = Job(name="bankdemo_to_dwh", source={"preset": "lab_mssql"}, staging={"preset": "warehouse_local"})
    job.schemas = {"staging": "stg_bankdemo", "clean": "curated", "reject": "curated_reject", "log": "dq_load"}
    for table in ("core.customer", "core.account", "core.transaction", "ref.currency"):
        job.selection.add(table)
    job.selection.picks["core.customer"].hide = {"national_id": "hash", "email": "shape", "phone": "shape"}
    job.checks = [c for c in load_checks(PACK) if c.table in job.selection.picks]
    job.transforms = {name: t for name, t in load_transforms(TRANSFORMS).items() if name in job.selection.picks}
    return job


def main(argv: list[str]) -> int:
    if "--example" in argv:
        print(example_job().to_yaml(), end="")
        return 0
    paths = [a for a in argv if not a.startswith("--")]
    if len(paths) != 1:
        print(__doc__)
        return 2
    try:
        with open(paths[0], encoding="utf-8") as handle:
            job = Job.from_yaml(handle.read())
    except OSError as exc:
        print(f"The job file {paths[0]} cannot be read: {exc.strerror or exc}")
        return 2
    except JobError as exc:
        print(f"The job file {paths[0]} cannot be used: {exc}")
        return 2
    report = run_job(job, dry_run="--dry-run" in argv)
    if not report.ok:
        print(report.summary)
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
