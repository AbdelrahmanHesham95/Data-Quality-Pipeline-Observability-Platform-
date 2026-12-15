"""Phase 14.10: checkpoint13 no longer counts the job's own warehouse schemas as "the staging schema showing up in a scan".

Usage: python3 scripts/patch_phase14_cp13.py       (from ~/dq-platform, on your computer; it needs only Python 3, no Docker)

Why: since the SQL Server write login may create schemas (Step 14.8), checkpoint13 runs its "staging in the source's own
database" part on SQL Server for the first time. That job makes the schemas cp13_mssql_curated, cp13_mssql_reject and
cp13_mssql_log inside the source. The read-only login can read them, so a scan lists them, and the check "a scan finds the
same tables as before the copy" failed. Those three are real tables of the database, not the staging schema. The check now
leaves them out and still fails if the staging schema (stg_...) shows up.
It changes one file by replacing an exact piece of text, then checks the result against a fingerprint. Run it twice and
the second run changes nothing ("already done").
"""
import hashlib
import sys

EDITS = {
    'scripts/checkpoint13.py': [
        (r'''    for kind in same_ok:
        seen[kind] = {t.full_name for t in scan_catalog(readers[kind], "bankdemo").tables}
''',
         r'''    for kind in same_ok:
        # The job's warehouse schemas (curated, reject, log) are real tables of this database, and a login that may read
        # them sees them. Only the staging schema must stay out of a scan.
        own = {name for key, name in names_for(kind, same=True).items() if key != "staging"}
        seen[kind] = {t.full_name for t in scan_catalog(readers[kind], "bankdemo").tables if t.schema not in own}
'''),
    ],
}

EXPECTED = {
    "scripts/checkpoint13.py": "74eefa38c9804c542dce14ec1e25a084",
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
