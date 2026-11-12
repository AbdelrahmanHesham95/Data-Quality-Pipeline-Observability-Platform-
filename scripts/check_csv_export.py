"""Self-test for the CSV export of bad rows. Needs no SQL Server and no browser.

Usage: python -m scripts.check_csv_export
"""
import csv
import io
import zipfile

from src.checks.definition import CheckDef
from src.checks.runner import CheckResult, run_checks
from src.checks.sample_db import make_minibank
from src.checks.suggest import suggest_checks
from src.inspector.scan import scan
from src.results.csv_export import csv_name, hide, load_bad_rows, rows_to_csv, safe_cell, zip_of_csvs
from src.results.masking import MaskPolicy

results = []


def check(label, ok):
    results.append((label, bool(ok)))


def read_csv(data: bytes):
    return list(csv.reader(io.StringIO(data.decode("utf-8-sig"))))


engine = make_minibank()
meta = scan(engine, "mini", profile=True)
suggestions = suggest_checks(meta)
checks = [s.check for s in suggestions]
ran = {r.check_id: r for r in run_checks(engine, checks, meta)}
by_id = {c.id: c for c in checks}
policy = MaskPolicy(salt="test-salt")

# ---- loading rows
channel = "core_transaction_channel_not_null"
loaded = load_bad_rows(engine, by_id[channel], ran[channel], limit=1000)
check("every bad row is loaded (206 empty channels)", len(loaded["rows"]) == 206 and not loaded["cut"])
check("the key column comes first", loaded["columns"][0] == "transaction_id")
cut = load_bad_rows(engine, by_id[channel], ran[channel], limit=50)
check("a limit cuts the rows and says so", len(cut["rows"]) == 50 and cut["cut"])
exact = load_bad_rows(engine, by_id[channel], ran[channel], limit=206)
check("a limit equal to the row count is not reported as cut", len(exact["rows"]) == 206 and not exact["cut"])
check("a limit of 0 or less still loads at least one row", len(load_bad_rows(engine, by_id[channel], ran[channel], limit=0)["rows"]) == 1)

nid = "core_customer_national_id_unique"
dup = load_bad_rows(engine, by_id[nid], ran[nid], limit=1000)
check("a unique check lists every row of each duplicated group (40 rows for 20 failures)",
      ran[nid].failed_rows == 20 and len(dup["rows"]) == 40)
type_check = CheckDef("t", "column_type", "core.customer", ["email"], {"expected": ["integer"]})
type_result = run_checks(engine, [type_check], meta)[0]
typed = load_bad_rows(engine, type_check, type_result, 100)
check("a column_type check lists the columns from the scan", type_result.status == "fail" and len(typed["rows"]) == 1)

# ---- hiding
columns, rows, hidden = hide("core.customer", dup["columns"], dup["rows"], policy)
position = columns.index("national_id")
check("national ids are hidden in the loaded rows", all(str(r[position]).startswith("h:") for r in rows))
check("the hidden columns are reported", hidden.get("national_id") == "hash")
fingerprints = [r[position] for r in rows]
check("duplicates still show as pairs of the same fingerprint", all(fingerprints.count(f) == 2 for f in set(fingerprints)))
columns, real, hidden = hide("core.customer", dup["columns"], dup["rows"], None)
check("real values only when no policy is given", not hidden and not str(real[0][position]).startswith("h:"))
check("hiding does not change the loaded rows", not str(dup["rows"][0][position]).startswith("h:"))
check("no rows, nothing to hide", hide("core.customer", ["a"], [], policy) == (["a"], [], {}))

# ---- the CSV itself
data = rows_to_csv(columns, rows)
check("the file starts with a byte-order mark for Excel", data.startswith(b"\xef\xbb\xbf"))
table = read_csv(data)
check("the CSV has a header and one line per row", table[0] == columns and len(table) == 1 + len(rows))
check("None becomes an empty cell", "" in [c for row in read_csv(rows_to_csv(["a", "b"], [[1, None]])) for c in row])
arabic = read_csv(rows_to_csv(["name"], [["محمد أحمد"]]))
check("Arabic text survives", arabic[1] == ["محمد أحمد"])
check("commas, quotes and new lines inside a value are kept",
      read_csv(rows_to_csv(["a"], [['x, "y"\nz']]))[1] == ['x, "y"\nz'])

# ---- formula safety
check("text that starts with = becomes text", safe_cell("=1+1") == "'=1+1" and safe_cell("@SUM(A1)") == "'@SUM(A1)")
check("text that starts with + or - and is not a number becomes text", safe_cell("-cmd") == "'-cmd" and safe_cell("+x") == "'+x")
check("a plain negative number is left alone", safe_cell(-5) == -5 and safe_cell("-5") == "-5" and safe_cell("+20.5") == "+20.5")
check("control characters are removed", safe_cell("a\x00b\x07c") == "abc")
check("dates and decimals become plain text", safe_cell(__import__("datetime").date(2026, 1, 2)) == "2026-01-02")

# ---- file names
used = set()
check("a file name is made safe", csv_name("a/b:c d", used) == "a_b_c_d.csv")
check("the same name twice gets a number", csv_name("a/b:c d", used) == "a_b_c_d_2.csv")
check("a very long name is shortened", len(csv_name("x" * 300)) <= 84)
check("an empty name still gives a name", csv_name("///") == "check.csv")

# ---- the ZIP
packed = zip_of_csvs(engine, checks, list(ran.values()), policy)
archive = zipfile.ZipFile(io.BytesIO(packed["bytes"]))
failing = [r for r in ran.values() if r.status == "fail"]
check(f"the ZIP has one CSV per failing check ({len(failing)}) plus a summary",
      len(packed["files"]) == len(failing) and "_summary.csv" in archive.namelist() and len(archive.namelist()) == len(failing) + 1)
summary = read_csv(archive.read("_summary.csv"))
check("the summary lists every file", len(summary) == 1 + len(failing) and summary[0][0] == "file")
total = sum(int(r[5]) for r in summary[1:])
check("the files hold every bad row (444 failures + 20 extra rows of duplicate pairs)", total == 444 + 20)
text_in_zip = " ".join(archive.read(n).decode("utf-8-sig") for n in archive.namelist())
check("no national id in clear text anywhere in the ZIP", "290000" not in text_in_zip)
small = zip_of_csvs(engine, checks, list(ran.values()), policy, limit=10)
check("a limit cuts every file and the ZIP says which", all(n <= 10 for n in small["files"].values()) and len(small["cut"]) > 0)
check("the summary says which files were cut", any(r[6] == "yes" for r in read_csv(zipfile.ZipFile(io.BytesIO(small["bytes"])).read("_summary.csv"))[1:]))
clear = zip_of_csvs(engine, checks, list(ran.values()), None)
clear_text = " ".join(zipfile.ZipFile(io.BytesIO(clear["bytes"])).read(n).decode("utf-8-sig") for n in packed["files"])
check("with no policy the real national ids are in the files", "290000" in clear_text)
passing = CheckResult("p", "not_null", "core.customer", ["email"], "warning", "", "pass")
check("a passing check writes no file", "p.csv" not in zip_of_csvs(engine, checks, [passing], policy)["files"])

print()
for label, ok in results:
    print(f"{'ok  ' if ok else 'FAIL'} {label}")
print(f"\n{sum(ok for _, ok in results)} of {len(results)} passed")
raise SystemExit(0 if all(ok for _, ok in results) else 1)
