"""Run a saved job by hand, or list and validate the jobs in the jobs/ folder.

Usage: python -m scripts.run_job --list                 (every job and whether its file is valid)
       python -m scripts.run_job bankdemo_daily         (run one job and save its results)

The exit code says what happened: 0 every check passed, 1 some checks failed
(the run itself worked), 2 the run could not happen (no connection, nothing saved).
"""
import sys

from src.jobs.definition import JOBS_FOLDER, JobConfigError, load_job, load_jobs
from src.jobs.runner import EXIT_ERROR, JobError, run_job


def show_list() -> int:
    jobs, errors = load_jobs(JOBS_FOLDER)
    print(f"{'job':<28}{'checks':>7}  {'connection':<14}{'saves to':<20}description")
    for j in jobs:
        print(f"{j.name:<28}{len(j.checks):>7}  {j.connection:<14}{','.join(j.results):<20}{j.description[:40]}")
    for name, problem in errors.items():
        print(f"\nPROBLEM in {name}:\n  " + problem.replace("\n", "\n  "))
    print(f"\n{len(jobs)} valid job(s), {len(errors)} file(s) with problems")
    return 1 if errors else 0


def main(argv: list[str]) -> int:
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return EXIT_ERROR
    if argv[0] == "--list":
        return show_list()
    try:
        job = load_job(f"{JOBS_FOLDER}/{argv[0]}.yml")
    except FileNotFoundError:
        print(f"There is no job called '{argv[0]}'. Run with --list to see the jobs.")
        return EXIT_ERROR
    except JobConfigError as exc:
        print(f"The job file has problems:\n  " + str(exc).replace("\n", "\n  "))
        return EXIT_ERROR
    print(f"running job '{job.name}' ({len(job.checks)} checks)...")
    try:
        outcome = run_job(job, progress=lambda n, total, r: print(f"  {n:>3}/{total}  {r.status.upper():<7}{r.check_id}"))
    except JobError as exc:
        print(f"\nTHE JOB COULD NOT RUN: {exc}")
        return EXIT_ERROR
    s = outcome.summary
    print(f"\n{s['checks']} checks: {s['pass']} pass, {s['fail']} fail, {s['error']} error, {s['skipped']} skipped; "
          f"{s['failed_rows']} failing rows")
    for place, problem in outcome.saved.items():
        print(f"  saved to {place}: " + ("OK" if not problem else f"NOT SAVED ({problem})"))
    print(f"run id {outcome.run.run_id}")
    print("RESULT: " + ("all checks passed" if outcome.status == "pass" else "some checks FAILED"))
    return outcome.exit_code


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
