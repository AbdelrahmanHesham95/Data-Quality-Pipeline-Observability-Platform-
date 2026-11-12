"""Self-test for saved jobs and the job runner, on the SQLite copy of BankDemo.
Needs no SQL Server and no browser.

Usage: python -m scripts.check_jobs
"""
import os
import re
import tempfile

from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from src.checks.definition import load_checks, parse_checks
from src.checks.sample_db import make_minibank
from src.jobs.definition import (JobConfigError, JobDef, job_to_yaml, load_job, load_jobs, parse_job,
                                 save_job, validate_job)
from src.jobs.runner import JobError, open_connection, run_job
from src.results.store import ResultStore
from scripts import make_job, run_job as run_job_cli

results = []


def check(label, ok):
    results.append((label, bool(ok)))


def raises(fn, exception, text=""):
    try:
        fn()
    except exception as exc:
        return text in str(exc)
    return False


def memory_store():
    store = ResultStore(create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}))
    store.create()
    return store


pack = load_checks("src/checks/packs/bankdemo.yml")
good = JobDef("bankdemo_daily", pack, description="all planted defects", results=["checked", "local"])

# ---- 1. what a valid job is
check("a complete job has no problems", validate_job(good) == [])
check("a bad name is reported", any("name" in p for p in validate_job(JobDef("Bad Name", pack))))
check("a job without checks is reported", any("no checks" in p for p in validate_job(JobDef("a", []))))
check("a job whose checks are all switched off is reported",
      any("switched off" in p for p in validate_job(JobDef("a", [c.__class__(**{**c.__dict__, "enabled": False}) for c in pack]))))
check("a bad connection is reported", any("connection" in p for p in validate_job(JobDef("a", pack, connection="mssql://x"))))
check("env:NAME is accepted as a connection and as a place",
      validate_job(JobDef("a", pack, connection="env:SOURCE_URL", results=["local", "env:RESULTS_URL"])) == [])
check("a password-carrying url: place is refused",
      any("password" in p for p in validate_job(JobDef("a", pack, results=["url:postgresql://u:p@h/d"]))))
check("'checked' needs the demo connection",
      any("demo" in p for p in validate_job(JobDef("a", pack, connection="env:X", results=["checked"]))))
check("no place to save is reported", any("at least one" in p for p in validate_job(JobDef("a", pack, results=[]))))
check("tolerance outside 0-100 is reported", any("tolerance" in p for p in validate_job(JobDef("a", pack, tolerance_pct=150))))

# ---- 2. writing and reading a job file
text = job_to_yaml(good)
check("the file holds no secret", not re.search(r"password|passwd|secret", text, re.I))
with tempfile.TemporaryDirectory() as folder:
    path = save_job(good, folder)
    back = load_job(path)
    check("a job survives writing and reading unchanged", back == good)
    check("no temporary file is left behind", os.listdir(folder) == ["bankdemo_daily.yml"])
    check("saving an invalid job is refused", raises(lambda: save_job(JobDef("a", []), folder), JobConfigError, "no checks"))
    check("a refused save writes nothing", os.listdir(folder) == ["bankdemo_daily.yml"])
    again = save_job(JobDef("bankdemo_daily", pack[:3], results=["local"]), folder)
    check("saving again replaces the file", len(load_job(again).checks) == 3)

    open(os.path.join(folder, "wrong_name.yml"), "w").write(text)
    open(os.path.join(folder, "broken.yml"), "w").write("job: broken\nchecks: [")
    open(os.path.join(folder, "odd.yml"), "w").write("job: odd\nnonsense: 1\nchecks:\n  - {id: x, type: not_null}\n")
    jobs, errors = load_jobs(folder)
    check("good files load, bad ones are reported and skipped", [j.name for j in jobs] == ["bankdemo_daily"] and len(errors) == 3)
    check("a file whose name differs from the job is explained", "must match" in errors["wrong_name.yml"])
    check("invalid YAML is explained, not a crash", "not valid YAML" in errors["broken.yml"])
    check("an unknown setting is named", "nonsense" in errors["odd.yml"])
    check("a missing folder means no jobs", load_jobs(os.path.join(folder, "nothing")) == ([], {}))
check("parse_job lists the mistakes of a bad check", raises(
    lambda: parse_job({"job": "a", "checks": [{"id": "x", "type": "pattern", "table": "core.customer", "columns": ["email"]}]}),
    JobConfigError, "like"))

# ---- 3. running a job on the BankDemo copy
engine = make_minibank()
mine = memory_store()
outcome = run_job(good, engine=engine, stores={"mine": mine}, database_name="mini")
s = outcome.summary
check("the run finds all 15 planted defects and 2 passing checks", (s["fail"], s["pass"], s["error"]) == (15, 2, 0))
check("444 failing rows in total", s["failed_rows"] == 444)
check("a run with failing checks has status fail and exit code 1", outcome.status == "fail" and outcome.exit_code == 1)
check("the results were saved", outcome.saved == {"mine": ""})
row = mine.get_run(outcome.run.run_id)
check("the saved run carries the job name", row["pack_name"] == "bankdemo_daily" and row["failed_rows_total"] == 444)
# when the runner builds the places itself (as it does for a real job) it hides sensitive columns before saving
with tempfile.TemporaryDirectory() as folder:
    os.environ["JOB_RESULTS_URL"] = f"sqlite:///{folder}/results.db"
    masked_job = JobDef("masked", pack, connection="env:JOB_SOURCE_URL", results=["env:JOB_RESULTS_URL"])
    masked = run_job(masked_job, engine=engine, database_name="mini")
    file_store = ResultStore(create_engine(os.environ["JOB_RESULTS_URL"]))
    saved = {r["check_id"]: r for r in file_store.get_results(masked.run.run_id)}
    all_text = " ".join(str(c) for r in saved.values() for row in r["sample_rows"] for c in row)
    check("national ids are hidden in what the runner saved", saved["duplicate_national_id"]["sample_rows"][0][1].startswith("h:"))
    check("no 14-digit national id appears anywhere in the saved samples", not re.search(r"\d{14}", all_text))
    file_store.engine.dispose()
os.environ.pop("JOB_RESULTS_URL")

easy = run_job(JobDef("easy", pack, tolerance_pct=5), engine=engine, stores={"mine": memory_store()}, database_name="mini")
check("a tolerance lets small problems pass (2% empty emails)", easy.summary["fail"] < 15)
only_good = [c for c in pack if c.id in ("customer_has_rows", "balance_is_decimal")]
clean = run_job(JobDef("clean", only_good), engine=engine, stores={"mine": memory_store()}, database_name="mini")
check("a job with only good data has status pass and exit code 0", clean.status == "pass" and clean.exit_code == 0)
check("a column_type check works in a job (the table layout is read)", clean.summary["pass"] == 2)

# ---- 4. the run could not happen
check("a switched-off job is refused", raises(lambda: run_job(JobDef("x", pack, enabled=False), engine=engine, stores={}), JobError, "switched off"))
check("an invalid job is refused", raises(lambda: run_job(JobDef("x", []), engine=engine, stores={}), JobError, "not valid"))
dead = create_engine("sqlite:////no_such_folder/none.db")
check("no connection is a JobError, not a failed check", raises(lambda: run_job(good, engine=dead, stores={}), JobError, "cannot connect"))
missing = JobDef("m", parse_checks({"checks": [{"id": "nope", "type": "not_null", "table": "core.missing_table", "columns": ["x"]}]}))
check("every check crashing is a JobError", raises(lambda: run_job(missing, engine=engine, stores={"mine": memory_store()}), JobError, "every check failed"))
broken = ResultStore(create_engine("sqlite:////no_such_folder/results.db"))
check("results that cannot be saved anywhere are a JobError",
      raises(lambda: run_job(JobDef("c", only_good), engine=engine, stores={"b": broken}, database_name="mini"), JobError, "saved anywhere"))
partly = run_job(JobDef("p", only_good), engine=engine, stores={"good": memory_store(), "broken": broken}, database_name="mini")
check("one broken place does not stop the others and is reported",
      partly.saved["good"] == "" and partly.saved["broken"] != "" and partly.status == "pass")

# ---- 5. connection settings come from the environment, never from the file
saved_env = {k: os.environ.pop(k, None) for k in ("MSSQL_HOST", "MSSQL_DB", "MSSQL_READER_USER", "MSSQL_READER_PASSWORD", "JOB_SOURCE_URL")}
check("demo settings missing: a JobError that names them", raises(lambda: open_connection(good), JobError, "MSSQL_HOST"))
check("env:NAME not set: a JobError that names it",
      raises(lambda: open_connection(JobDef("a", pack, connection="env:JOB_SOURCE_URL", results=["local"])), JobError, "JOB_SOURCE_URL"))
os.environ["JOB_SOURCE_URL"] = "sqlite://"
eng, writer, name = open_connection(JobDef("a", pack, connection="env:JOB_SOURCE_URL", results=["local"]))
check("env:NAME builds an engine from the variable", eng.dialect.name == "sqlite" and writer is None)
for k, v in saved_env.items():
    os.environ.pop(k, None)
    if v is not None:
        os.environ[k] = v

# ---- 6. the two command-line tools
with tempfile.TemporaryDirectory() as folder:
    here = os.getcwd()
    os.chdir(folder)
    try:
        code = make_job.main(["my_job", os.path.join(here, "src/checks/packs/bankdemo.yml"), "--results", "local"])
        check("make_job writes jobs/my_job.yml", code == 0 and len(load_job("jobs/my_job.yml").checks) == 17)
        check("make_job explains a bad name instead of crashing", make_job.main(["Bad Name", os.path.join(here, "src/checks/packs/bankdemo.yml")]) == 2)
        check("make_job explains a missing pack", make_job.main(["x", "no_such_pack.yml"]) == 2)
        check("--list is happy with valid files", run_job_cli.main(["--list"]) == 0)
        open("jobs/bad.yml", "w").write("job: bad\nchecks: []\n")
        check("--list reports a broken file with exit code 1", run_job_cli.main(["--list"]) == 1)
        check("a job that does not exist gives exit code 2", run_job_cli.main(["nothing_here"]) == 2)
        check("a job file with problems gives exit code 2", run_job_cli.main(["bad"]) == 2)
        os.environ.pop("MSSQL_HOST", None)
        check("a job that cannot run gives exit code 2", run_job_cli.main(["my_job"]) == 2)
    finally:
        os.chdir(here)

print()
for label, ok in results:
    print(f"{'ok  ' if ok else 'FAIL'} {label}")
print(f"\n{sum(ok for _, ok in results)} of {len(results)} passed")
raise SystemExit(0 if all(ok for _, ok in results) else 1)
