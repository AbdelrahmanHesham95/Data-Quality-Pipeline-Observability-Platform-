"""Look inside what was saved and prove that no national id is there in clear text.

For each place it takes the latest run, reads every saved sample, and compares
every cell with the real national ids in core.customer.

Usage: python -m scripts.verify_masking                 (checked + local)
       python -m scripts.verify_masking checked local url:sqlite:////app/output/dq_results.db
"""
import re
import sys


def inspect_place(store, national_ids):
    """Return a summary of the latest run saved in one store."""
    runs = store.list_runs(1)
    if not runs:
        return {"run_id": None}
    run_id = runs[0]["run_id"]
    results = store.get_results(run_id)
    cells = [str(c) for r in results for row in r["sample_rows"] for c in row if c is not None]
    leaked = [c for c in cells if c in national_ids or re.search(r"\d{14}", c)
              or any(i in c for i in national_ids)]
    return {"run_id": run_id, "results": {r["check_id"]: r for r in results}, "cells": len(cells),
            "rows": sum(len(r["sample_rows"]) for r in results),
            "hashed": sum(c.startswith("h:") for c in cells), "leaked": len(leaked)}


def main():
    from sqlalchemy import text

    from src.connectors.mssql import make_engine
    from src.results.locations import build_store, parse_location

    reader = make_engine()
    with reader.connect() as conn:
        ids = {r[0] for r in conn.execute(text("SELECT national_id FROM core.customer WHERE national_id IS NOT NULL"))}
    print(f"comparing against {len(ids)} real national ids\n")

    problems = 0
    for spec in sys.argv[1:] or ["checked", "local"]:
        location = parse_location(spec)
        info = inspect_place(build_store(location, checked_engine=reader), ids)
        if info["run_id"] is None:
            print(f"{location.label}: no runs saved yet")
            problems += 1
            continue
        print(f"{location.label}: run {info['run_id']}")
        print(f"   {info['rows']} sample rows saved, {info['hashed']} hashed values, "
              f"national ids found in clear text: {info['leaked']}")
        if info["rows"] == 0 or info["leaked"]:
            problems += 1
        for cid in ("duplicate_national_id", "invalid_email_format"):
            r = info["results"].get(cid)
            if r and r["sample_rows"]:
                print(f"   {cid}: {r['sample_columns']}")
                for row in r["sample_rows"][:4]:
                    print(f"      {row}")
        print()
    print("MASKING OK: no national id in clear text" if not problems else "PROBLEM: see above")
    raise SystemExit(1 if problems else 0)


if __name__ == "__main__":
    main()
