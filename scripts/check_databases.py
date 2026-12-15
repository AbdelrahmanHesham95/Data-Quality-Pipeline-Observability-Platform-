"""The same checks, the same answers, on every database that is available.

For each database it can reach (SQL Server, PostgreSQL, Oracle), this test scans BankDemo,
runs the BankDemo check pack and compares everything: tables, columns, types, keys,
relationships, and the number of failing rows of every check. Each database is also
compared with the answer key (lab.answer_key). Then it saves the results where the tool saves
them (the dq schema) and reads them back.

Usage: python -m scripts.check_databases
       python -m scripts.check_databases postgresql oracle     (only these)
"""
from __future__ import annotations

import os
import sys

from sqlalchemy import text

from src.checks.definition import load_checks
from src.checks.runner import run_checks, summarize
from src.inspector.profile import profile_table
from src.inspector.scan import scan
from src.results.store import ResultStore, RunInfo

PACK = "src/checks/packs/bankdemo.yml"
# Schemas to leave out of the scan, named by the caller (checkpoint13 names the warehouse schemas that its same-database
# job makes inside the source while this test runs). Empty when the test is run by hand.
IGNORED = tuple(n.strip() for n in os.environ.get("DQ_IGNORE_SCHEMAS", "").split(",") if n.strip())
ENV_NEEDED = {
    "mssql": ["MSSQL_HOST", "MSSQL_DB", "MSSQL_READER_USER", "MSSQL_READER_PASSWORD"],
    "postgresql": ["PG_READER_USER", "PG_READER_PASSWORD"],
    "oracle": ["ORACLE_READER_USER", "ORACLE_READER_PASSWORD"],
}


def engines_from_environment(wanted: list[str] | None = None) -> tuple[dict, dict, list[str]]:
    """({kind: reader engine}, {kind: writer engine or None}, [what was skipped and why])."""
    readers, writers, skipped = {}, {}, []
    for kind, names in ENV_NEEDED.items():
        if wanted and kind not in wanted:
            continue
        missing = [n for n in names if not os.environ.get(n)]
        if missing:
            skipped.append(f"{kind}: settings missing ({', '.join(missing)})")
            continue
        try:
            if kind == "mssql":
                from src.connectors.mssql import make_engine, make_writer_engine
            elif kind == "postgresql":
                from src.connectors.postgres import make_engine, make_writer_engine
            else:
                from src.connectors.oracle import make_engine, make_writer_engine
            engine = make_engine()
            with engine.connect() as conn:
                conn.execute(text("SELECT 1 FROM dual" if kind == "oracle" else "SELECT 1"))
            readers[kind] = engine
            try:
                writers[kind] = make_writer_engine()
            except KeyError:
                writers[kind] = None
        except Exception as exc:
            skipped.append(f"{kind}: cannot connect ({' '.join(str(getattr(exc, 'orig', exc)).split())[:90]})")
    return readers, writers, skipped


def _generic(meta) -> dict:
    """{table: {column: generic type}}. Oracle's DATE holds a time too, so it counts as a date here."""
    fix = {"timestamp": "date"} if meta.dialect == "oracle" else {}
    return {t.full_name: {c.name: ("date" if c.generic_type == "timestamp" and meta.dialect == "oracle"
                                   and c.native_type.lower() == "date" else c.generic_type)
                          for c in t.columns} for t in meta.tables}


def run(readers: dict, writers: dict | None = None) -> bool:
    done = []

    def check(label, ok, detail=""):
        done.append(bool(ok))
        print(f"{'ok  ' if ok else 'FAIL'} {label}" + (f"\n       {detail}" if detail and not ok else ""))

    kinds = list(readers)
    print(f"comparing: {', '.join(kinds)}\n")
    pack = load_checks(PACK)
    metas, runs, keys = {}, {}, {}
    for kind, engine in readers.items():
        metas[kind] = scan(engine, "BankDemo", exclude_schemas=IGNORED)
        runs[kind] = {r.check_id: r for r in run_checks(engine, pack, metas[kind])}
        with engine.connect() as conn:
            keys[kind] = dict(conn.execute(text("SELECT check_name, expected_count FROM lab.answer_key")).all())

    # ---- each database on its own
    for kind in kinds:
        meta, results = metas[kind], list(runs[kind].values())
        s = summarize(results)
        check(f"[{kind}] scan found the lab tables ({len(meta.tables)} tables and views)",
              {"core.customer", "core.account", "core.transaction", "core.loan", "ref.branch", "ref.currency",
               "lab.answer_key"} <= {t.full_name for t in meta.tables})
        check(f"[{kind}] the answer key holds {len(keys[kind])} defects, {sum(keys[kind].values())} rows",
              len(keys[kind]) == 15 and sum(keys[kind].values()) == 444)
        check(f"[{kind}] 17 checks: 2 pass, 15 fail, no errors",
              (s["checks"], s["pass"], s["fail"], s["error"]) == (17, 2, 15, 0),
              "; ".join(f"{r.check_id}: {r.error}" for r in results if r.status == "error") or str(s))
        wrong = [n for n, want in keys[kind].items() if n not in runs[kind] or runs[kind][n].failed_rows != want]
        check(f"[{kind}] every planted defect is found with the exact count (444 failing rows)",
              not wrong and s["failed_rows"] == 444, ", ".join(wrong))

    # ---- all databases against the first one
    base = kinds[0]
    for kind in kinds[1:]:
        check(f"[{kind} = {base}] the same tables and views",
              {t.full_name for t in metas[kind].tables} == {t.full_name for t in metas[base].tables},
              f"{sorted({t.full_name for t in metas[kind].tables} ^ {t.full_name for t in metas[base].tables})}")
        a, b = _generic(metas[base]), _generic(metas[kind])
        diff = [f"{t}.{c}: {a[t].get(c)} / {b[t].get(c)}" for t in a if t in b for c in set(a[t]) | set(b[t])
                if a[t].get(c) != b[t].get(c)]
        check(f"[{kind} = {base}] the same columns, with the same generic types", not diff, "; ".join(diff[:6]))
        keys_a = {t.full_name: (t.primary_key, sorted(map(tuple, t.unique_constraints))) for t in metas[base].tables if t.kind == "table"}
        keys_b = {t.full_name: (t.primary_key, sorted(map(tuple, t.unique_constraints))) for t in metas[kind].tables if t.kind == "table"}
        check(f"[{kind} = {base}] the same primary keys and unique constraints", keys_a == keys_b)
        rel = lambda m: sorted((r.from_table, tuple(r.from_columns), r.to_table, r.declared) for r in m.relationships)  # noqa: E731
        check(f"[{kind} = {base}] the same relationships, declared and inferred ({len(metas[base].relationships)})",
              rel(metas[kind]) == rel(metas[base]), f"{rel(metas[kind])}")
        same = [c for c in runs[base] if (runs[base][c].status, runs[base][c].total_rows, runs[base][c].failed_rows)
                != (runs[kind][c].status, runs[kind][c].total_rows, runs[kind][c].failed_rows)]
        check(f"[{kind} = {base}] every check gives the same status, rows examined and failing rows", not same, ", ".join(same))

    # ---- profile one table everywhere
    profiles = {}
    for kind, engine in readers.items():
        table = metas[kind].table("core.customer")
        profile_table(engine, table)
        profiles[kind] = {c.name: (c.profile.null_count, c.profile.distinct) for c in table.columns}
    check("the profile of core.customer gives the same null and distinct counts everywhere",
          all(profiles[k] == profiles[base] for k in kinds[1:]) and profiles[base]["email"][0] == 40,
          str({k: profiles[k]["email"] for k in kinds}))

    # ---- save the results where the tool saves them, and read them back
    for kind, writer in (writers or {}).items():
        if writer is None or kind not in readers:
            continue
        try:
            store = ResultStore(writer, schema="dq")
            store.create()
            run_info = RunInfo(database_name="BankDemo", dialect=kind, pack_name=f"check_databases_{kind}")
            store.save(run_info, list(runs[kind].values()))
            back = ResultStore(readers[kind], schema="dq").get_results(run_info.run_id)
            check(f"[{kind}] results saved in the dq schema and read back by the reader ({len(back)} of 17)",
                  len(back) == 17 and sum(r["failed_rows"] for r in back) == 444)
        except Exception as exc:
            check(f"[{kind}] results saved in the dq schema and read back", False,
                  " ".join(str(getattr(exc, "orig", exc)).split())[:200])

    print(f"\n{sum(done)} of {len(done)} passed")
    return all(done)


def main(argv: list[str]) -> int:
    readers, writers, skipped = engines_from_environment(argv or None)
    for line in skipped:
        print(f"skipped {line}")
    if len(readers) < 1:
        print("no database could be reached")
        return 2
    if len(readers) == 1:
        print("only one database is reachable, so nothing can be compared across databases (the answer key is still checked)\n")
    ok = run(readers, writers)
    print("ALL DATABASES AGREE" if ok and len(readers) > 1 else ("OK" if ok else "FAILED"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
