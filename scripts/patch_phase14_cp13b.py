"""Phase 14.11: the comparison of the three databases ignores the warehouse schemas that checkpoint13's own job makes.

Usage: python3 scripts/patch_phase14_cp13b.py       (from ~/dq-platform, on your computer; it needs only Python 3, no Docker)
Run it after scripts/patch_phase14_cp13.py.

Why: checkpoint13 runs a job that keeps staging and the warehouse inside the SQL Server source. While the job's schemas
(cp13_mssql_curated, cp13_mssql_reject, cp13_mssql_log) exist, the step "the comparison of the three databases still agrees"
scanned them as tables of SQL Server and found that SQL Server has more tables than PostgreSQL and Oracle (20 of 26 passed).
Now checkpoint13 tells scripts/check_databases.py which schemas are its own (the environment setting DQ_IGNORE_SCHEMAS) and
the comparison leaves them out. Run by hand, check_databases behaves as before. The staging schema (stg_...) is still
skipped by the scan itself.
It changes two files by replacing exact pieces of text, then checks each result against a fingerprint. Run it twice and
the second run changes nothing ("already done").
"""
import hashlib
import sys

EDITS = {
    'scripts/check_databases.py': [
        (r'''PACK = "src/checks/packs/bankdemo.yml"
''',
         r'''PACK = "src/checks/packs/bankdemo.yml"
# Schemas to leave out of the scan, named by the caller (checkpoint13 names the warehouse schemas that its same-database
# job makes inside the source while this test runs). Empty when the test is run by hand.
IGNORED = tuple(n.strip() for n in os.environ.get("DQ_IGNORE_SCHEMAS", "").split(",") if n.strip())
'''),
        (r'''        metas[kind] = scan(engine, "BankDemo")
''',
         r'''        metas[kind] = scan(engine, "BankDemo", exclude_schemas=IGNORED)
'''),
    ],
    'scripts/checkpoint13.py': [
        (r'''    compared = subprocess.run([sys.executable, "-m", "scripts.check_databases"], capture_output=True, text=True)
''',
         r'''    ignore = ",".join(n for k in same_ok for key, n in names_for(k, same=True).items() if key != "staging")
    compared = subprocess.run([sys.executable, "-m", "scripts.check_databases"], capture_output=True, text=True,
                              env={**os.environ, "DQ_IGNORE_SCHEMAS": ignore})
'''),
    ],
}

EXPECTED = {
    "scripts/check_databases.py": "1bcaebe97981dedaff642ede2ebf5b41",
    "scripts/checkpoint13.py": "b051f58c9ff4c7c9183f7d606d7d1eb8",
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
