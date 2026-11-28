"""Phase 9: bring the README, the architecture page and the demo script up to date with the warehouse page.

Usage: python3 scripts/patch_phase9_docs.py       (from ~/dq-platform, on your computer; it needs only Python 3, no Docker)

It changes three text files that already exist. For each file it replaces a few exact pieces of text,
then checks the result against a fingerprint. Run it twice and the second run changes nothing ("already done").
"""
import hashlib
import sys

EDITS = {
    "README.md": [
        ("The sidebar has seven pages. Work through them in order the first time.",
         "The sidebar has eight pages. Work through them in order the first time."),
        ("   the runs you saved. For a first look, fill it with a demo history: `python -m scripts.seed_demo_history`.\n",
         "   the runs you saved. For a first look, fill it with a demo history: `python -m scripts.seed_demo_history`.\n"
         "8. **Warehouse.** Moves the rows that passed the checks into a warehouse, a local PostgreSQL database or Azure SQL\n"
         "   Database in the cloud, and keeps the rows that failed apart. You see a preview first.\n"),
        ("| `src/jobs`, `src/analytics` | Saved jobs, the quality score, and the history behind the dashboard |\n",
         "| `src/jobs`, `src/analytics` | Saved jobs, the quality score, and the history behind the dashboard |\n"
         "| `src/warehouse` | Moving the clean rows into a warehouse: the targets (local, Azure SQL) and the loader |\n"),
        ("docker compose exec app python -m scripts.seed_demo_history          # eight weekly demo runs, so the dashboard has a trend\n",
         "docker compose exec app python -m scripts.seed_demo_history          # eight weekly demo runs, so the dashboard has a trend\n"
         "docker compose exec app python -m scripts.create_warehouse           # once: the local warehouse database (dwh)\n"
         "docker compose exec app python -m scripts.load_warehouse --dry-run   # what would move into the warehouse, nothing written\n"
         "docker compose exec app python -m scripts.load_warehouse             # move the clean rows of BankDemo into the local warehouse\n"),
        ("## Adding a database type\n",
         "## Moving clean data to a warehouse\n\n"
         "Page 8 (and `scripts/load_warehouse.py`) moves the rows that passed the checks into a warehouse and keeps the rest apart.\n\n"
         "- A row that breaks a row-level check you selected (not null, unique, pattern, allowed values, forbidden values, range,\n"
         "  reference or column compare) is **rejected**. It goes to a reject table, with the names of the checks it broke.\n"
         "  Every other row is **clean** and goes to the warehouse. Checks about a whole table (row count, column type, custom SQL)\n"
         "  cannot say which row is bad, so they reject nothing.\n"
         "- A row whose parent row was rejected is rejected too: a bad account takes its transactions with it, so the warehouse\n"
         "  never holds a row that points at nothing.\n"
         "- Nothing is written before you have seen the preview. Afterwards the same checks run on the warehouse and must find\n"
         "  0 failing rows.\n"
         "- In the warehouse you find three schemas: `clean` (the good rows, one table per source table, for example\n"
         "  `clean.core_account`), `reject` (the bad rows, with a `reject_reason` column) and `dq_load` (a log with one line per\n"
         "  table and load). A table needs a primary key to be split. You can replace the tables each time, or add only the rows\n"
         "  that are not there yet.\n\n"
         "Two warehouses are ready to use. The **local warehouse** is the database `dwh` in the tool's PostgreSQL:\n"
         "`python -m scripts.create_warehouse` creates it and `python -m scripts.ping_warehouse local` tests it.\n"
         "**Azure SQL Database** is the cloud option: put `AZURE_SQL_HOST`, `AZURE_SQL_DB`, `AZURE_SQL_USER` and\n"
         "`AZURE_SQL_PASSWORD` in `.env`, run `docker compose up -d app`, and test with `python -m scripts.ping_warehouse azure`.\n"
         "Azure accepts connections only from addresses its firewall knows, so add your computer's address in the Azure portal\n"
         "first (SQL server, then Networking). On the web page you can also type the details of any SQL Server or PostgreSQL database.\n\n"
         "Rows moved to a cloud database leave your computer. Tick **Hide sensitive values** on the page (or use `--hide-sensitive`)\n"
         "to write fingerprints instead of national ids, emails and phones.\n\n"
         "## Adding a database type\n"),
    ],
    "docs/architecture.md": [
        ('    DASH["Dashboard numbers: the history of saved runs"]\n',
         '    DASH["Dashboard numbers: the history of saved runs"]\n'
         '    WH["Warehouse loader: clean rows, reject rows, proof"]\n'),
        ('  subgraph Saved["Where results are saved"]\n',
         '  subgraph Warehouses["Warehouses (write login)"]\n'
         '    LDWH[("Local warehouse: PostgreSQL dwh")]\n'
         '    AZ[("Azure SQL Database")]\n'
         '  end\n\n'
         '  subgraph Saved["Where results are saved"]\n'),
        ("  DASH --> UI\n",
         "  DASH --> UI\n"
         "  SUG --> WH\n"
         "  MS --> WH\n"
         "  PG --> WH\n"
         "  OR --> WH\n"
         "  WH --> LDWH\n"
         "  WH --> AZ\n"
         "  UI --> WH\n"),
        ("   the failing checks and how both move over time. It never runs a check itself.\n",
         "   the failing checks and how both move over time. It never runs a check itself.\n"
         "9. **Move.** The warehouse loader (`src/warehouse`, page 8) asks the selected row-level checks which rows are bad, then\n"
         "   streams every table once: bad rows (and the rows of their rejected parents) go to a reject table, the others to the\n"
         "   clean table of the warehouse, in one transaction per table. A count in the warehouse verifies the table, and the same\n"
         "   checks run on the warehouse prove it is clean. The source is only ever read.\n"),
    ],
    "docs/demo_script.md": [
        ("# Demo script (about twelve minutes)", "# Demo script (about fifteen minutes)"),
        ("## 8. The same on another database (1 minute)",
         "## 8. Move the clean rows (3 minutes)\n\n"
         "Run `docker compose exec app python -m scripts.create_warehouse` once. On **2. Choose checks** keep the suggestions, open\n"
         "**8. Warehouse**, choose the local warehouse, press **Connect**, then **Preview what would move**. Say: the rows that break\n"
         "a check stay out; the numbers are in the table, and a transaction of a rejected account is rejected with it. Press **Move\n"
         "the clean rows**: the page then runs the same checks on the warehouse and shows 0 failing rows. Show the three schemas\n"
         "`clean`, `reject` (with the reason of each row) and `dq_load`. For the cloud, say that the same page connects to Azure SQL\n"
         "Database once its settings are in `.env`, and that sensitive columns can be written as fingerprints.\n\n"
         "## 9. The same on another database (1 minute)"),
    ],
}

EXPECTED = {
    "README.md": "f4e689a4bff14f0a38034e5748a8d538",
    "docs/architecture.md": "64d4ecd5724b6d6ccbbfff3983efc293",
    "docs/demo_script.md": "b2e3ae93c9020388b183d46c434185f9",
}


def main() -> int:
    problems = 0
    for path, pairs in EDITS.items():
        with open(path, encoding="utf-8") as f:
            text = f.read()
        changed = False
        for old, new in pairs:
            if new in text:
                continue                                  # this piece is already done
            if text.count(old) != 1:
                print(f"PROBLEM {path}: the text to replace is not there exactly once:\n{old[:90]}...")
                problems += 1
                break
            text = text.replace(old, new)
            changed = True
        else:
            if changed:
                with open(path, "w", encoding="utf-8") as f:
                    f.write(text)
            fingerprint = hashlib.md5(text.encode("utf-8")).hexdigest()
            state = "OK" if fingerprint == EXPECTED[path] else f"DIFFERENT (fingerprint {fingerprint})"
            print(f"{'changed' if changed else 'already done':<13} {path}  {state}")
            problems += state != "OK"
    print("\nPATCH OK" if not problems else "\nPATCH FAILED: a file with a PROBLEM or DIFFERENT line needs a look. Send me this output")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
