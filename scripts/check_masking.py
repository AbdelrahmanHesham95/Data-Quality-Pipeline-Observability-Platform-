"""Self-test for masking, on the SQLite copy of BankDemo. Needs no SQL Server.

Usage: python -m scripts.check_masking
"""
import os
import re
import stat
import tempfile

from sqlalchemy import create_engine, text
from sqlalchemy.pool import StaticPool

from src.checks.definition import load_checks
from src.checks.runner import CheckResult, run_checks
from src.checks.sample_db import make_minibank
from src.results.masking import MaskPolicy, default_policy, get_salt, mask_sample, mode_from_name
from src.results.store import ResultStore, RunInfo

results_list = []


def check(label, ok):
    results_list.append((label, bool(ok)))


engine = make_minibank()
pack = load_checks("src/checks/packs/bankdemo.yml")
results = {r.check_id: r for r in run_checks(engine, pack, sample_limit=None)}
policy = MaskPolicy(salt="test-salt")

# ---- 1. national ids: hidden, but duplicates are still visibly duplicates
dup = results["duplicate_national_id"]
cols, rows = policy.apply(dup.table, dup.sample_columns, dup.sample_rows)
raw_ids = {r[1] for r in dup.sample_rows}
check("the duplicate sample has 40 rows (20 pairs)", len(rows) == 40)
check("no national id is left in clear text", not any(v in raw_ids for r in rows for v in r))
check("hashes look like h: plus 12 hex characters", all(re.fullmatch(r"h:[0-9a-f]{12}", r[1]) for r in rows))
check("each duplicated id still shows as a pair (20 different hashes for 40 rows)", len({r[1] for r in rows}) == 20)
check("the key column stays readable", [r[0] for r in rows] == [r[0] for r in dup.sample_rows])
check("the original result is not changed", dup.sample_rows[0][1] in raw_ids and not str(dup.sample_rows[0][1]).startswith("h:"))
check("same value and salt give the same hash", policy.hide("29000", "hash") == policy.hide("29000", "hash"))
check("a different salt gives a different hash", MaskPolicy(salt="other").hide("29000", "hash") != policy.hide("29000", "hash"))

# ---- 2. emails keep their shape; empty values stay empty
bad_mail = results["invalid_email_format"]
_, m = policy.apply(bad_mail.table, bad_mail.sample_columns, bad_mail.sample_rows)
check("a bad email still shows the missing @ (shape kept)", all("@" not in r[1] and "." in r[1] for r in m))
check("letters and digits are replaced by *", all(re.fullmatch(r"[*.]+", r[1]) for r in m))
check("a good email would keep its @", policy.hide("a.b@x.com", "shape") == "*.*@*.***")
null_mail = results["null_email"]
_, m = policy.apply(null_mail.table, null_mail.sample_columns, null_mail.sample_rows)
check("empty values stay empty (so not-null problems stay visible)", all(r[1] is None for r in m))
arabic = policy.hide("محمد@مثال.com", "shape")
check("Arabic letters are hidden too", arabic == "****@****.***" and not any(ch.isalnum() for ch in arabic))

# ---- 3. columns that are not sensitive are left alone
for cid in ("orphan_account_id", "future_birth_date", "negative_balance", "end_before_start"):
    r = results[cid]
    check(f"{cid}: sample unchanged", policy.apply(r.table, r.sample_columns, r.sample_rows)[1] == r.sample_rows)

# ---- 4. what the column names say
expected = {"national_id": "hash", "NationalID": "hash", "passport_no": "hash", "iban": "hash", "tax_id": "hash",
            "card_number": "hash", "email": "shape", "work_email": "shape", "mobile_phone": "shape",
            "user_password": "redact", "api_token": "redact",
            "customer_id": None, "amount": None, "tax_amount": None, "classname": None, "birth_date": None,
            "transaction_id": None, "account_number": None}
wrong = {n: (mode_from_name(n), want) for n, want in expected.items() if mode_from_name(n) != want}
check(f"column names are classified correctly ({len(expected)} examples)", not wrong)
if wrong:
    print("   differences:", wrong)

# ---- 5. flagging, clearing, and detecting by value
custom = MaskPolicy(salt="s", extra={"core.account.balance": "redact", "Status": "hash"}, safe={"email"})
check("a flagged column is hidden", custom.mode_for("core.account", "balance", []) == "redact")
check("a flag without a table applies to every table", custom.mode_for("core.loan", "status", []) == "hash")
check("a cleared column is not hidden even if its name says so", custom.mode_for("core.customer", "email", []) is None)
detect = MaskPolicy(salt="s")
check("emails under an innocent name are found by their values", detect.mode_for("t", "contact", ["a@b.com"]) == "hash")
check("14-digit strings under an innocent name are found", detect.mode_for("t", "ref", ["29001010101010"]) == "hash")
check("ordinary codes are not touched", detect.mode_for("t", "code", ["ACC0000000001", "x"]) is None)
check("numbers (not text) are not guessed at", detect.mode_for("t", "big", [29001010101010]) is None)
check("value detection can be switched off", MaskPolicy(salt="s", detect_values=False).mode_for("t", "ref", ["29001010101010"]) is None)
for bad in (lambda: MaskPolicy(salt=""), lambda: MaskPolicy(salt="s", extra={"x": "blur"})):
    try:
        bad()
        ok = False
    except ValueError:
        ok = True
    check("a policy without a salt, or with an unknown mode, is refused", ok)

# ---- 6. the salt: from the environment, or a private file that stays the same
os.environ.pop("DQ_MASK_SALT", None)
with tempfile.TemporaryDirectory() as folder:
    path = os.path.join(folder, "sub", ".mask_salt")
    first, second = get_salt(path), get_salt(path)
    check("a salt file is created once and then reused", first == second and len(first) == 32)
    check("the salt file is private (owner only)", stat.S_IMODE(os.stat(path).st_mode) == 0o600)
os.environ["DQ_MASK_SALT"] = "from-environment"
check("DQ_MASK_SALT wins when it is set", get_salt("/nonexistent/x") == "from-environment")
os.environ.pop("DQ_MASK_SALT")

# ---- 7. end to end: through the store, then look at everything that was saved
all_ids = {r[0] for r in engine.connect().execute(text("SELECT national_id FROM core.customer")) if r[0]}
store = ResultStore(create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}),
                    sample_filter=mask_sample(policy))
store.create()
run = RunInfo(database_name="BankDemo", dialect="mssql")
store.save(run, list(results.values()))
saved = store.get_results(run.run_id)
saved_text = " ".join(str(c) for r in saved for row in r["sample_rows"] for c in row)
rows_saved = sum(len(r["sample_rows"]) for r in saved)
check("samples were saved (not blank)", rows_saved > 100)
check("none of the 2000 national ids appears anywhere in what was saved",
      not any(i in saved_text for i in all_ids) and not re.search(r"\d{14}", saved_text))
by_id = {r["check_id"]: r for r in saved}
check("the saved duplicate sample holds hashes", by_id["duplicate_national_id"]["sample_rows"][0][1].startswith("h:"))
check("the saved orphan sample is still readable", by_id["orphan_account_id"]["sample_rows"][0] == [499, 900499])
check("the default policy builds from a salt", default_policy().salt != "")

failed = 0
for label, ok in results_list:
    failed += not ok
    print(f"{'ok  ' if ok else 'FAIL'} {label}")
print(f"\n{len(results_list) - failed} of {len(results_list)} passed")
raise SystemExit(1 if failed else 0)
