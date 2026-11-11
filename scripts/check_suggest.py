"""Self-test for check suggestions. Needs no SQL Server.

Usage: python -m scripts.check_suggest
"""
import os
import tempfile

from sqlalchemy import text

from src.checks.definition import load_checks, validate
from src.checks.runner import run_checks
from src.checks.sample_db import make_minibank
from src.checks.suggest import signature, suggest_checks, to_yaml
from src.inspector.model import (CheckConstraint, Column, ColumnProfile, DatabaseMeta,
                                 Relationship, Table)
from src.inspector.scan import scan

results = []


def check(label, ok):
    results.append((label, bool(ok)))


# ---- 1. on the BankDemo copy: every planted defect is suggested AND found exactly
engine = make_minibank()
meta = scan(engine, "mini", profile=True)
found = suggest_checks(meta)
pack = {c.id: c for c in load_checks("src/checks/packs/bankdemo.yml")}
with engine.connect() as c:
    expected = dict(c.execute(text("SELECT check_name, expected_count FROM lab.answer_key")).all())
by_sig = {signature(s.check): s for s in found}
run = {r.check_id: r for r in run_checks(engine, [s.check for s in found], meta)}
for cid, n in expected.items():
    s = by_sig.get(signature(pack[cid]))
    got = run[s.check.id].failed_rows if s else None
    check(f"{cid}: suggested as '{s.check.id if s else '-'}', finds {got}, planted {n}", got == n)

# ---- 2. quality of the suggestions
check("every suggestion is a valid check", all(validate(s.check) == [] for s in found))
check("ids are unique", len({s.check.id for s in found}) == len(found))
check("every suggestion has a reason and a basis", all(s.reason and s.basis for s in found))
check("no suggested check crashes", all(r.status != "error" for r in run.values()))

# ---- 3. the pack can be written and read back unchanged
with tempfile.TemporaryDirectory() as folder:
    path = os.path.join(folder, "suggested.yml")
    with open(path, "w", encoding="utf-8") as f:
        f.write(to_yaml(found))
    check("YAML round trip gives the same checks", load_checks(path) == [s.check for s in found])
    check("the YAML explains why", "# why (profile): 40 of 2000 rows" in open(path).read())

# ---- 4. choosing, and what happens without profiling
check("only={'referential'} keeps just those", {s.check.type for s in suggest_checks(meta, only={"referential"})} == {"referential"})
plain = suggest_checks(scan(engine, "mini"))
kinds = {s.check.type for s in plain}
check("without profiling there are no data-based suggestions",
      not kinds & {"not_null", "allowed_values", "row_count"} and {"referential", "range", "unique"} <= kinds)

# ---- 5. rules on a hand-made description (edge cases)
def col(name, native="text", generic="string", nullable=True, pk=False, profile=None):
    return Column(name, native, generic, nullable, is_primary_key=pk, profile=profile)

def prof(rows, nulls=0, distinct=None, top=None):
    nn = rows - nulls
    return ColumnProfile(rows, nn, nulls, nulls * 100.0 / rows, distinct, top_values=top or [])

t = Table("s", "t", columns=[
    col("amount", "int", "integer", False, True),                         # primary key named amount
    col("national_id", profile=prof(1000, 0, 1000)),                      # already unique by constraint
    col("passport", profile=prof(1000, 0, 400)),                          # many repeats: not an identifier
    col("serial_number", profile=prof(1000, 0, 1000)),                    # identifier-like, all different
    col("email", nullable=False),                                         # NOT NULL but still format-checked
    col("status", profile=prof(1000, 0, 3, [["a", 600], ["b", 395], ["c", 5]])),
    col("kind", profile=prof(1000, 0, 3, [["a", 600], ["b", 395], ["c", 5]])),
    col("tiny", profile=prof(50, 0, 3, [["a", 25], ["b", 20], ["c", 5]])),   # too few rows
    col("half_empty", profile=prof(1000, 600)),                           # 60% empty: not a "should be filled"
    col("few_empty", profile=prof(1000, 50)),                             # 5% empty
    col("never_empty", profile=prof(1000, 0)),
    col("price_text", "varchar(20)"),                                     # a number stored as text
    col("joined_on", "varchar(20)"),                                      # a date stored as text
    col("start_on", "date", "date"), col("end_on", "date", "date"),
    col("owner_id", "int", "integer"), col("boss_id", "int", "integer"), col("pair_id", "int", "integer"),
], unique_constraints=[["national_id"]],
   check_constraints=[CheckConstraint("CK", "([status]='a' OR [status]='b')")], row_count=1000)
other = Table("s", "o", columns=[col("id", "int", "integer", False, True)], row_count=500)
view = Table("s", "v", kind="view", columns=[col("email")])
hand = DatabaseMeta("h", "mssql", tables=[t, other, view], relationships=[
    Relationship("s.t", ["owner_id"], "s.o", ["id"], declared=True),
    Relationship("s.t", ["boss_id"], "s.o", ["id"], declared=False, confidence=0.95, evidence="same name"),
    Relationship("s.t", ["pair_id", "pair_id"], "s.o", ["id", "id"], declared=False, confidence=0.9)])
sug = suggest_checks(hand)
sigs = {(s.check.type, s.check.columns[0] if s.check.columns else "") for s in sug}
check("a primary key is never given amount rules", ("range", "amount") not in sigs and ("forbidden_values", "amount") not in sigs)
check("a column the database keeps unique is skipped", ("unique", "national_id") not in sigs)
check("an id-like column with many repeats is skipped", ("unique", "passport") not in sigs)
check("an id-like column with all different values is suggested", ("unique", "serial_number") in sigs)
check("a NOT NULL email column still gets a format check", ("pattern", "email") in sigs)
check("a column covered by a CHECK constraint gets no value list", ("allowed_values", "status") not in sigs)
kind_s = next(s for s in sug if s.check.type == "allowed_values" and s.check.columns == ["kind"])
check("allowed values keep the common ones and flag the rare one", kind_s.check.params["values"] == ["a", "b"] and "c (5 rows)" in kind_s.reason)
check("too few rows: no value list", ("allowed_values", "tiny") not in sigs)
check("60% empty is not suggested, 5% empty is, 0% is not",
      ("not_null", "half_empty") not in sigs and ("not_null", "few_empty") in sigs and ("not_null", "never_empty") not in sigs)
check("a number stored as text is flagged", ("column_type", "price_text") in sigs)
check("a date stored as text is flagged", ("column_type", "joined_on") in sigs)
cmp_ = [s for s in sug if s.check.type == "column_compare"]
check("start_on / end_on becomes end_on >= start_on", len(cmp_) == 1 and cmp_[0].check.columns == ["end_on", "start_on"])
refs = [s.check.columns for s in sug if s.check.type == "referential"]
check("declared and two-column links are skipped, the inferred one is suggested", refs == [["boss_id"]])
check("views get no suggestions", all(s.check.table != "s.v" for s in sug))
check("hand-made suggestions are all valid", all(validate(s.check) == [] for s in sug))

failed = 0
for label, ok in results:
    failed += not ok
    print(f"{'ok  ' if ok else 'FAIL'} {label}")
print(f"\n{len(results) - failed} of {len(results)} passed")
raise SystemExit(1 if failed else 0)
