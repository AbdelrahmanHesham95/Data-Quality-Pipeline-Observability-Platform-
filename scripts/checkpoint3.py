"""Checkpoint 3: scan BankDemo and verify everything Phase 3 built.

Usage: python -m scripts.checkpoint3
"""
import os

from src.connectors.mssql import make_engine
from src.inspector.scan import scan


def run_checks(meta) -> list[tuple[str, bool]]:
    tables = [t for t in meta.tables if t.kind == "table"]
    views = [t for t in meta.tables if t.kind == "view"]
    declared = {(r.from_table, r.to_table) for r in meta.relationships if r.declared}
    inferred = {(r.from_table, r.to_table) for r in meta.relationships if not r.declared}
    columns = [c for t in tables for c in t.columns]
    comments = [t.full_name for t in meta.tables if t.comment] + \
               [f"{t.full_name}.{c.name}" for t in meta.tables for c in t.columns if c.comment]

    def col(table, name):
        t = meta.table(table)
        return next((c for c in t.columns if c.name == name), None) if t else None

    def nulls(table, name):
        c = col(table, name)
        return (c.profile.null_count, c.profile.null_pct) if c and c.profile else None

    acc = meta.table("core.account")
    return [
        ("7 tables found", len(tables) == 7),
        ("1 view found (core.v_account_summary)",
         [v.full_name for v in views] == ["core.v_account_summary"]),
        ("tool schema 'dq' is not scanned", "dq" not in [s.lower() for s in meta.schemas]),
        ("2 declared relationships",
         declared == {("core.account", "core.customer"), ("core.customer", "ref.branch")}),
        ("3 inferred relationships",
         inferred == {("core.account", "ref.currency"), ("core.transaction", "core.account"),
                      ("core.loan", "core.customer")}),
        ("1 procedure, 1 trigger, 1 sequence",
         len(meta.routines) == 1 and len(meta.triggers) == 1 and len(meta.sequences) == 1),
        ("check constraint CK_account_type",
         acc is not None and [c.name for c in acc.check_constraints] == ["CK_account_type"]),
        ("unique constraint on account_number",
         acc is not None and acc.unique_constraints == [["account_number"]]),
        ("3 comments", len(comments) == 3),
        ("no column left as 'unknown' type", all(c.generic_type != "unknown" for c in columns)),
        ("core.transaction has 20,000 rows",
         meta.table("core.transaction") is not None
         and meta.table("core.transaction").row_count == 20000),
        ("customer.email: 40 nulls (2.00%)", nulls("core.customer", "email") == (40, 2.0)),
        ("customer.birth_date: 10 nulls (0.50%)", nulls("core.customer", "birth_date") == (10, 0.5)),
        ("transaction.channel: 206 nulls (1.03%)", nulls("core.transaction", "channel") == (206, 1.03)),
    ]


if __name__ == "__main__":
    meta = scan(make_engine(), os.environ["MSSQL_DB"], profile=True)
    checks = run_checks(meta)
    failed = 0
    for label, ok in checks:
        failed += not ok
        print(f"{'ok  ' if ok else 'FAIL'} {label}")
    print(f"\n{len(checks) - failed} of {len(checks)} passed")
    print("CHECKPOINT 3 PASSED" if not failed else "CHECKPOINT 3 FAILED")
    raise SystemExit(1 if failed else 0)
