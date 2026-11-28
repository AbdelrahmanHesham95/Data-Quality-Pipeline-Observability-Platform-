# Data Quality Tool

A tool that looks at any database, suggests checks for it, runs them, saves the results and scores every table.
It works on **SQL Server, PostgreSQL and Oracle**, and it has a web page for people and saved jobs for schedules.

The tool only **reads** the data it checks. Results are saved separately: inside the checked database (in a
schema called `dq`, through a second login that can write only there), in the tool's own PostgreSQL, or in any
other database you name. Sensitive columns (national ids, emails, phones) are hidden before anything is saved.

The project comes with a practice database called **BankDemo**, built the same way on all three databases,
with 15 planted defects (444 bad rows) so you can see that the tool finds exactly what is wrong.

## What you need

- Windows 11 with WSL2 and Ubuntu, or any Linux computer
- Docker Desktop (on Windows, with its WSL integration switched on for Ubuntu)
- About 8 GB of memory for Docker if you run all three databases (Oracle alone needs about 2 GB)
- Git, and VS Code if you want to read or edit the files

## Start it the first time

Run these in the project folder, in the Ubuntu terminal.

```bash
cp .env.example .env                                         # the settings and passwords (for your own computer only)
sed -i "s/^AIRFLOW_UID=.*/AIRFLOW_UID=$(id -u)/" .env         # so the containers write files as you
docker compose build app                                     # builds the tool's image (a few minutes the first time)
docker compose up -d                                         # PostgreSQL, Airflow, SQL Server and the tool
docker compose up -d --wait oracle                           # Oracle Free (about 1 GB to download the first time)
docker compose exec app python -m scripts.seed_mssql         # BankDemo in SQL Server
docker compose exec app python -m scripts.seed_postgres      # BankDemo in PostgreSQL
docker compose exec app python -m scripts.seed_oracle        # BankDemo in Oracle
docker compose exec app python -m scripts.checkpoint7        # proves everything works (ends with CHECKPOINT 7 PASSED)
```

You can leave out the lines of a database you do not want: the tool works with any of the three.
To start the web page:

```bash
docker compose exec app bash scripts/run_ui.sh               # then open http://localhost:8501
```

Stop the web page with Ctrl+C. Stop everything with `docker compose stop`; `docker compose down -v` also deletes the data.

## Use the web page

The sidebar has eight pages. Work through them in order the first time.

1. **Connect and scan.** Choose the database type. Tick "Use this project's demo settings" to use BankDemo, or type
   the host, port, database (for Oracle: the service name), user and password of your own database. The scan lists
   tables, columns, keys and the relations between tables, including the ones nobody declared.
2. **Choose checks.** The tool suggests checks and says why. Untick what you do not want, and build your own.
3. **Run.** Runs the checks and shows what failed, with a sample of the bad rows (sensitive values hidden).
4. **Save and history.** Saves the run where you choose, and downloads the bad rows as Excel or CSV.
5. **Jobs.** Saves a set of checks as a file in `jobs/` and runs it by hand.
6. **Analytics.** A quality score from 0 to 100 for every table, worked out from a saved run.
7. **Dashboard.** The score of every table, the checks that keep failing and how they move from week to week, read from
   the runs you saved. For a first look, fill it with a demo history: `python -m scripts.seed_demo_history`.
8. **Warehouse.** Moves the rows that passed the checks into a warehouse, a local PostgreSQL database or Azure SQL
   Database in the cloud, and keeps the rows that failed apart. You see a preview first.

## What is where

| Folder | What it holds |
| --- | --- |
| `src/connectors` | How to connect to each database type (settings come from `.env`) |
| `src/inspector` | The scanner: tables, columns, keys, relationships, profile, and each database's own catalog readers |
| `src/checks` | The check templates, the SQL generator and the runner |
| `src/results` | The results store, masking, and the Excel and CSV exports |
| `src/jobs`, `src/analytics` | Saved jobs, the quality score, and the history behind the dashboard |
| `src/warehouse` | Moving the clean rows into a warehouse: the targets (local, Azure SQL) and the loader |
| `src/lab` | BankDemo written once, so the same lab exists on every database |
| `src/ui` | The web page |
| `scripts` | Seed scripts, command-line tools and every self-test |
| `docs` | The architecture diagram and the demo script |

The picture of how the parts fit is in [docs/architecture.md](docs/architecture.md).
A ten-minute demonstration is in [docs/demo_script.md](docs/demo_script.md).

## Command line

```bash
docker compose exec app python -m scripts.run_checks                 # the BankDemo checks on SQL Server
docker compose exec app python -m scripts.make_job bankdemo_daily src/checks/packs/bankdemo.yml   # save the checks as a job
docker compose exec app python -m scripts.run_job --list             # the saved jobs and whether each is valid
docker compose exec app python -m scripts.run_job bankdemo_daily     # run one job (exit code 0 pass, 1 fail, 2 could not run)
docker compose exec app python -m scripts.check_databases            # the same checks on all three databases, compared
docker compose exec app python -m scripts.seed_demo_history          # eight weekly demo runs, so the dashboard has a trend
docker compose exec app python -m scripts.create_warehouse           # once: the local warehouse database (dwh)
docker compose exec app python -m scripts.load_warehouse --dry-run   # what would move into the warehouse, nothing written
docker compose exec app python -m scripts.load_warehouse             # move the clean rows of BankDemo into the local warehouse
```

The command-line tools of the early phases use the SQL Server lab. The web page and `check_databases` work with all
three databases. A saved job checks a database through a connection URL kept in an environment variable
(`env:NAME` in the job file), so it can point at any of them.

## The tests

Every `scripts/check_*.py` is a self-test that needs no database server (they use a small SQLite copy of BankDemo)
and ends with `N of N passed`. The ones that need the real databases are `check_databases`, `check_ui_databases`
and the checkpoints. `checkpoint7` runs the final proof: the same 17 checks give the same answers on SQL Server,
PostgreSQL and Oracle, and the web page connects to each of them. On your computer, without Docker,
`python3 scripts/check_project_docs.py` checks that this README and the docs match the project.

## Moving clean data to a warehouse

Page 8 (and `scripts/load_warehouse.py`) moves the rows that passed the checks into a warehouse and keeps the rest apart.

- A row that breaks a row-level check you selected (not null, unique, pattern, allowed values, forbidden values, range,
  reference or column compare) is **rejected**. It goes to a reject table, with the names of the checks it broke.
  Every other row is **clean** and goes to the warehouse. Checks about a whole table (row count, column type, custom SQL)
  cannot say which row is bad, so they reject nothing.
- A row whose parent row was rejected is rejected too: a bad account takes its transactions with it, so the warehouse
  never holds a row that points at nothing.
- Nothing is written before you have seen the preview. Afterwards the same checks run on the warehouse and must find
  0 failing rows.
- In the warehouse you find three schemas: `clean` (the good rows, one table per source table, for example
  `clean.core_account`), `reject` (the bad rows, with a `reject_reason` column) and `dq_load` (a log with one line per
  table and load). A table needs a primary key to be split. You can replace the tables each time, or add only the rows
  that are not there yet.

Two warehouses are ready to use. The **local warehouse** is the database `dwh` in the tool's PostgreSQL:
`python -m scripts.create_warehouse` creates it and `python -m scripts.ping_warehouse local` tests it.
**Azure SQL Database** is the cloud option: put `AZURE_SQL_HOST`, `AZURE_SQL_DB`, `AZURE_SQL_USER` and
`AZURE_SQL_PASSWORD` in `.env`, run `docker compose up -d app`, and test with `python -m scripts.ping_warehouse azure`.
Azure accepts connections only from addresses its firewall knows, so add your computer's address in the Azure portal
first (SQL server, then Networking). On the web page you can also type the details of any SQL Server or PostgreSQL database.

Rows moved to a cloud database leave your computer. Tick **Hide sensitive values** on the page (or use `--hide-sensitive`)
to write fingerprints instead of national ids, emails and phones.

## Adding a database type

A new type needs four things: a connector in `src/connectors`, a catalog reader in `src/inspector` for the extras
(procedures, triggers, comments), an entry in `src/ui/connection.py`, and a seed. Copy what PostgreSQL did:
`src/connectors/postgres.py`, `src/inspector/postgres_extras.py` and `scripts/seed_postgres.py` are the smallest example.

## Not in this version

Scheduling with Airflow and alert emails are planned for a later version. Airflow runs, but no job is
scheduled in it yet. The dashboard is page 7 of this tool; a Grafana dashboard is not part of this version. The tool profiles the first N rows of a table, not a random sample.
