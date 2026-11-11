"""Load the BankDemo check pack and prove that mistakes are caught.
Needs no database.

Usage: python -m scripts.check_definitions
"""
from collections import Counter

from src.checks.definition import CheckConfigError, load_checks, parse_checks

PACK = "src/checks/packs/bankdemo.yml"

checks = load_checks(PACK)
print(f"loaded {len(checks)} checks from {PACK}\n")
print(f"  {'id':<24} {'type':<17} {'table':<18} columns")
for c in checks:
    print(f"  {c.id:<24} {c.type:<17} {c.table:<18} {', '.join(c.columns)}")
print()
print("by type:", dict(sorted(Counter(c.type for c in checks).items())))
print()


def rejected(label, checks_list, expected_words):
    """A bad pack must be refused, and the message must say what is wrong."""
    try:
        parse_checks({"checks": checks_list})
    except CheckConfigError as e:
        ok = all(w in str(e) for w in expected_words)
    else:
        ok = False
    return label, ok


tests = [
    ("pack loads 17 checks", len(checks) == 17),
    ("15 ids match the planted defects", sum(c.type != "row_count" and c.type != "column_type" for c in checks) == 15),
    rejected("unknown type is refused",
             [{"id": "a", "type": "nulll", "table": "s.t", "columns": ["x"]}], ["unknown type"]),
    rejected("missing parameter is refused",
             [{"id": "a", "type": "referential", "table": "s.t", "columns": ["x"]}],
             ["ref_table", "ref_column"]),
    rejected("duplicate id is refused",
             [{"id": "a", "type": "not_null", "table": "s.t", "columns": ["x"]},
              {"id": "a", "type": "not_null", "table": "s.t", "columns": ["y"]}], ["used twice"]),
    rejected("bad severity is refused",
             [{"id": "a", "type": "not_null", "table": "s.t", "columns": ["x"], "severity": "huge"}],
             ["severity"]),
    rejected("table without schema is refused",
             [{"id": "a", "type": "not_null", "table": "customer", "columns": ["x"]}],
             ["schema.table"]),
    rejected("wrong number of columns is refused",
             [{"id": "a", "type": "column_compare", "table": "s.t", "columns": ["x"],
               "params": {"op": ">="}}], ["2 column"]),
    rejected("custom sql must be a SELECT",
             [{"id": "a", "type": "custom_sql", "params": {"sql": "DELETE FROM t"}}], ["SELECT"]),
]

failed = 0
for label, ok in tests:
    failed += not ok
    print(f"{'ok  ' if ok else 'FAIL'} {label}")
print(f"\n{len(tests) - failed} of {len(tests)} passed")
raise SystemExit(1 if failed else 0)
