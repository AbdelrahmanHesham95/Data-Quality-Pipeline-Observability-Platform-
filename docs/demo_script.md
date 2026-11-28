# Demo script (about fifteen minutes)

For showing the tool to a colleague. Use SQL Server first, then repeat steps 1 and 3 on PostgreSQL or Oracle to
show that the answers are the same. Start the web page with `docker compose exec app bash scripts/run_ui.sh`
and open http://localhost:8501. The numbers below are the real ones for BankDemo.

## 1. Connect (1 minute)

Choose **SQL Server**, tick "Use this project's demo settings" and press **Connect and scan**.
Say: the tool only reads; the login cannot change anything. The page shows **7 tables, 1 view** and the relations
between tables. Open the Relations list and point out the rows marked "inferred": nobody declared those links in
the database, the tool found them from names and from how well the values match.

## 2. Look at the data (1 minute)

Pick `core.customer` in "Columns of one table". Say: the table shows the type, the key and the percentage of empty values.
`email` is 2.0 % empty: that is the first defect the tool will report.

## 3. Choose checks (2 minutes)

Open **2. Choose checks**. The tool has suggested checks and written the reason beside each one. Untick one, then
build a check by hand: "Must match a pattern" on `core.customer.email`. Say: suggestions are a start, not a decision.

## 4. Run (2 minutes)

Open **3. Run** and press the run button. Say: the bank data has **15 planted defects, 444 bad rows**, and the tool
finds all 15 with the exact counts. Open a failing check and show the sample of bad rows. National ids and emails are hidden:
sensitive columns are masked before anything is shown or saved.

## 5. Save and export (1 minute)

Open **4. Save and history**, save inside the checked database, and download the bad rows as Excel. Say: the tool wrote
to a separate schema called `dq`, through a second login that cannot touch the data tables.

## 6. Jobs and scores (2 minutes)

Open **5. Jobs**, save the checks as a job and run it now. Open **6. Analytics**: every table has a score from 0 to 100,
and the worst table comes first. Say: a failed `error` check counts three times as much as a failed `info` check.

## 7. The dashboard (2 minutes)

Before the demo, run `docker compose exec app python -m scripts.seed_demo_history` once. Open **7. Dashboard** and choose the job
`bankdemo_demo_history`. Say: the newest run is the real one (15 failed checks, 444 failing rows); the seven weeks before it
are made up for the demo, which is why the job has a name of its own. Point at the chart of failing rows going down, at the
tables with their scores, and at the list of checks at the bottom: it says which ones are fixed, better or still the same.

## 8. Move the clean rows (3 minutes)

Run `docker compose exec app python -m scripts.create_warehouse` once. On **2. Choose checks** keep the suggestions, open
**8. Warehouse**, choose the local warehouse, press **Connect**, then **Preview what would move**. Say: the rows that break
a check stay out; the numbers are in the table, and a transaction of a rejected account is rejected with it. Press **Move
the clean rows**: the page then runs the same checks on the warehouse and shows 0 failing rows. Show the three schemas
`clean`, `reject` (with the reason of each row) and `dq_load`. For the cloud, say that the same page connects to Azure SQL
Database once its settings are in `.env`, and that sensitive columns can be written as fingerprints.

## 9. The same on another database (1 minute)

Go back to page 1, choose **PostgreSQL** (or **Oracle**), tick the demo settings and scan. Run the same checks.
The failing counts are identical. In a terminal, show the proof:

```bash
docker compose exec app python -m scripts.check_databases
```

It ends with `ALL DATABASES AGREE`.

## Questions you will get

- *Can it change my data?* No. The checked database is opened with a read-only login. Only the `dq` schema is written, and only if you choose to.
- *Is it slow on big tables?* The profile reads the first N rows (you choose N); checks run inside the database, so only counts and a small sample travel.
- *Where are the passwords?* In `.env`, which Git ignores. They never reach the browser, a label or an error message.
- *Which databases?* SQL Server, PostgreSQL and Oracle today. A new type needs a connector, a catalog reader and a seed (see the README).
