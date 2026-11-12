"""Turn a check pack (a YAML file of checks) into a saved job in the jobs/ folder.

Usage: python -m scripts.make_job bankdemo_daily src/checks/packs/bankdemo.yml
       python -m scripts.make_job bankdemo_daily src/checks/packs/bankdemo.yml --results checked,local --tolerance 0

The job is written to jobs/<name>.yml. Open it in VS Code to read or edit it.
"""
import argparse
import sys

from src.checks.definition import CheckConfigError, load_checks
from src.jobs.definition import JOBS_FOLDER, JobConfigError, JobDef, save_job


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Make a saved job from a check pack.")
    parser.add_argument("name", help="job name: lowercase letters, digits and underscores")
    parser.add_argument("pack", help="path of the check pack (YAML)")
    parser.add_argument("--description", default="")
    parser.add_argument("--connection", default="demo", help="demo (default) or env:NAME")
    parser.add_argument("--results", default="checked", help="comma list: checked, local, env:NAME")
    parser.add_argument("--tolerance", type=float, default=0.0, help="tolerated failing percent (default 0)")
    args = parser.parse_args(argv)
    try:
        checks = load_checks(args.pack)
        job = JobDef(args.name, checks, description=args.description, connection=args.connection,
                     results=[p.strip() for p in args.results.split(",") if p.strip()],
                     tolerance_pct=args.tolerance)
        path = save_job(job, JOBS_FOLDER)
    except (CheckConfigError, JobConfigError, OSError) as exc:
        print("Could not make the job:\n  " + str(exc).replace("\n", "\n  "))
        return 2
    print(f"saved {path} with {len(checks)} checks")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
