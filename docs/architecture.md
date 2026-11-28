# Architecture

The tool is one Python program (the `app` container) that talks to databases through SQLAlchemy.
Everything that differs between databases lives in a few small places: the connector, the catalog reader and the
SQL dialect that SQLAlchemy writes. Everything else is shared, which is why a check gives the same answer on every database.

```mermaid
flowchart LR
  subgraph Targets["Databases being checked (read-only login)"]
    MS[(SQL Server)]
    PG[(PostgreSQL)]
    OR[(Oracle)]
  end

  subgraph Tool["Data Quality Tool (the app container)"]
    UI["Web page (Streamlit)"]
    JOB["Saved jobs (YAML files)"]
    CON["Connectors and settings"]
    SCAN["Scanner: tables, columns, keys, relations, profile"]
    CAT["Catalog readers: one per database type"]
    SUG["Suggested checks"]
    SQL["SQL generator (SQLAlchemy, one dialect per database)"]
    RUN["Check runner"]
    MASK["Masking of sensitive values"]
    SCORE["Quality score per table"]
    DASH["Dashboard numbers: the history of saved runs"]
    WH["Warehouse loader: clean rows, reject rows, proof"]
  end

  subgraph Warehouses["Warehouses (write login)"]
    LDWH[("Local warehouse: PostgreSQL dwh")]
    AZ[("Azure SQL Database")]
  end

  subgraph Saved["Where results are saved"]
    CHK[("dq schema in the checked database (writer login)")]
    OPS[("Tool's own PostgreSQL (ops schema)")]
    ANY[("Any other database (connection URL)")]
  end

  UI --> CON
  JOB --> CON
  CON --> MS
  CON --> PG
  CON --> OR
  CON --> SCAN
  CAT --> SCAN
  SCAN --> SUG
  SUG --> RUN
  JOB --> RUN
  SQL --> RUN
  RUN --> MS
  RUN --> PG
  RUN --> OR
  RUN --> MASK
  MASK --> CHK
  MASK --> OPS
  MASK --> ANY
  CHK --> SCORE
  OPS --> SCORE
  SCORE --> UI
  CHK --> DASH
  OPS --> DASH
  DASH --> UI
  SUG --> WH
  MS --> WH
  PG --> WH
  OR --> WH
  WH --> LDWH
  WH --> AZ
  UI --> WH
```

## How a run flows

1. **Connect.** `src/ui/connection.py` (or a job's connection URL) turns the settings into a SQLAlchemy engine.
   The password stays inside the engine; it is never in a label or message.
2. **Scan.** `src/inspector/portable.py` reads what every database can tell through SQLAlchemy (tables, columns,
   keys, indexes, views). The catalog reader of that database adds what only it knows: procedures, triggers,
   sequences, check constraints, comments and row counts. System schemas are skipped, and so is the tool's own `dq` schema.
3. **Relations.** Declared foreign keys are read; undeclared ones are inferred from names and from how well the values overlap.
4. **Suggest.** `src/checks/suggest.py` proposes checks from the scan and the profile, each with its reason.
5. **Run.** `src/checks/sqlgen.py` writes each check as a SQLAlchemy statement. SQLAlchemy writes it in the
   dialect of the engine: `TOP` on SQL Server, `LIMIT` on PostgreSQL, `FETCH FIRST` and `FROM DUAL` on Oracle.
6. **Save.** The results store writes the run to the places you chose, after masking sensitive columns. The writer
   login can create tables only in `dq` (on Oracle, the user `DQ`).
7. **Score.** Analytics reads a saved run and scores each table by the weight of the checks that passed.
8. **Watch.** The dashboard (page 7) reads the saved runs of one job with `src/analytics/history.py` and shows the score,
   the failing checks and how both move over time. It never runs a check itself.
9. **Move.** The warehouse loader (`src/warehouse`, page 8) asks the selected row-level checks which rows are bad, then
   streams every table once: bad rows (and the rows of their rejected parents) go to a reject table, the others to the
   clean table of the warehouse, in one transaction per table. A count in the warehouse verifies the table, and the same
   checks run on the warehouse prove it is clean. The source is only ever read.

## What differs between the three databases

| Topic | SQL Server | PostgreSQL | Oracle |
| --- | --- | --- | --- |
| Driver | pyodbc with ODBC Driver 18 | psycopg2 | python-oracledb (thin mode, no client) |
| Where the database is named | database name | database name | service name (`FREEPDB1` in Oracle Free) |
| A schema is | a schema | a schema | a user |
| Names | stored as written | stored in lower case | stored in UPPER case, so the tool does not quote lower-case names |
| First N rows | `TOP (n)` | `LIMIT n` | `FETCH FIRST n ROWS ONLY` |
| Empty string | an empty string | an empty string | NULL (BankDemo has no empty strings, on purpose) |
| Row counts | catalog (`sys.partitions`) | `pg_class.reltuples` (estimate) | optimizer statistics (estimate) |
| Catalog readers | `src/inspector/mssql_extras.py` | `src/inspector/postgres_extras.py` | `src/inspector/oracle_extras.py` |
| The tool's results schema | `dq`, owned by `dq_writer` | `dq`, owned by `dq_writer` | user `DQ` |

## The test lab

`src/lab/bankdemo.py` defines BankDemo once, with generic column types, and builds it on PostgreSQL, Oracle and SQLite.
On SQL Server the same lab is built by the SQL files in `mssql/seed`, which follow the same rules, so the answer key
(`lab.answer_key`: 15 defects, 444 rows) is the same on every database. `scripts/check_databases.py` compares the
three databases with each other, and `scripts/checkpoint7.py` is the final proof.
