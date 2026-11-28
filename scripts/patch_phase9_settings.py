"""Phase 9: add the settings of the warehouses to the files that already exist.

Usage: python3 scripts/patch_phase9_settings.py       (from ~/dq-platform, on your computer; it needs only Python 3, no Docker)

It does two things:
  1. docker-compose.override.yml hands the warehouse settings to the tool's container
  2. .env.example and .env       add the settings of the warehouses (for .env, a password is made up for you
                                 and written there; it is never printed)
For the first it replaces a few exact pieces of text, then checks the result against a fingerprint.
Run it twice and the second run changes nothing ("already done").
"""
import hashlib
import os
import secrets
import sys

EDITS = {
    "docker-compose.override.yml": [
        ("      ORACLE_WRITER_PASSWORD: ${ORACLE_WRITER_PASSWORD}\n",
         "      ORACLE_WRITER_PASSWORD: ${ORACLE_WRITER_PASSWORD}\n"
         "      DWH_HOST: postgres\n"
         '      DWH_PORT: "5432"\n'
         "      DWH_DB: dwh\n"
         "      DWH_USER: dwh_loader\n"
         "      DWH_PASSWORD: ${DWH_LOADER_PASSWORD}\n"
         "      AZURE_SQL_HOST: ${AZURE_SQL_HOST:-}\n"
         "      AZURE_SQL_DB: ${AZURE_SQL_DB:-}\n"
         "      AZURE_SQL_USER: ${AZURE_SQL_USER:-}\n"
         "      AZURE_SQL_PASSWORD: ${AZURE_SQL_PASSWORD:-}\n"),
        ("#   - the settings the app container needs to reach PostgreSQL and Oracle (Phase 7)\n",
         "#   - the settings the app container needs to reach PostgreSQL and Oracle (Phase 7)\n"
         "#   - the settings of the warehouses: the local one and Azure SQL Database (Phase 9)\n"),
    ],
}

EXPECTED = {
    "docker-compose.override.yml": "65f63c48e9ad3be594a183d7fa77d9bb",
}

EXAMPLE_LINES = """
# Phase 9: the warehouse (where the clean rows go)
DWH_LOADER_PASSWORD=dwh_Loader_2026
# Azure SQL Database (the cloud warehouse). Leave empty if you do not use it, fill in to use it.
AZURE_SQL_HOST=
AZURE_SQL_DB=
AZURE_SQL_USER=
AZURE_SQL_PASSWORD=
"""


def edit_files() -> int:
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
    return problems


def add_settings() -> int:
    """Append the warehouse settings to .env.example and .env, when they are not there yet."""
    for path, example in ((".env.example", True), (".env", False)):
        if not os.path.exists(path):
            print(f"{'skipped':<13} {path}  (the file does not exist)" if not example else f"PROBLEM {path} is missing")
            if example:
                return 1
            continue
        with open(path, encoding="utf-8") as f:
            text = f.read()
        if "DWH_LOADER_PASSWORD=" in text:
            print(f"{'already done':<13} {path}")
            continue
        block = EXAMPLE_LINES if example else EXAMPLE_LINES.replace("dwh_Loader_2026", secrets.token_hex(12))
        with open(path, "a", encoding="utf-8") as f:
            f.write(("" if text.endswith("\n") or not text else "\n") + block)
        print(f"{'changed':<13} {path}  (warehouse settings added" + ("" if example else "; the password was made up and is not shown") + ")")
    return 0


def main() -> int:
    problems = edit_files() + add_settings()
    print("\nPATCH OK" if not problems else "\nPATCH FAILED: a file with a PROBLEM or DIFFERENT line needs a look. Send me this output")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
