"""Self-test of the row filter builder (src/flow/filters.py): every condition is built, run against the SQLite copy
of BankDemo with the same text() call the copy uses, and the rows it returns are counted against plain Python.

Usage: python -m scripts.check_filters
"""
import logging
import warnings

logging.disable(logging.CRITICAL)
warnings.filterwarnings("ignore")
from sqlalchemy import text

from src.checks.sample_db import make_minibank
from src.flow.filters import MAX_LIST, build_where, condition_sql, describe, filter_problems, new_filter, operators_for, \
    values_needed
from src.flow.selection import Selection, TablePick, validate_where
from src.inspector.scan import scan

results = []


def check(label, ok, detail=""):
    results.append((label, bool(ok)))
    if not ok and detail:
        print("       " + str(detail)[:600])


engine = make_minibank()
meta = scan(engine, "BankDemo")
quote = engine.dialect.identifier_preparer.quote
customer, account, txn = meta.table("core.customer"), meta.table("core.account"), meta.table("core.transaction")


def rows(table, *filters, dialect="sqlite"):
    where = build_where(list(filters), table, quote, dialect)
    assert not validate_where(where), (where, validate_where(where))
    with engine.connect() as conn:
        return conn.execute(text(f"SELECT COUNT(*) FROM {table.schema}.{quote(table.name)} WHERE {where}")).scalar_one(), where


def all_rows(table, sql):
    with engine.connect() as conn:
        return conn.execute(text(sql)).scalar_one()


F = new_filter

# ---- which conditions each type offers -----------------------------------------------------------------------
check("a text column offers contains, a number offers is between, a date offers is before, a flag offers is true",
      "contains" in operators_for("string") and "is between" in operators_for("integer")
      and "is before" in operators_for("timestamp") and "is true" in operators_for("boolean"))
check("a type that cannot be compared offers only empty and not empty",
      operators_for("binary") == operators_for("unknown") == ["is empty", "is not empty"])
check("how many values a condition needs",
      [values_needed(o) for o in ("is empty", "equals", "is between", "is one of")] == [0, 1, 2, "many"])

# ---- text -----------------------------------------------------------------------------------------------------
n_active = all_rows(account, "SELECT COUNT(*) FROM core.account WHERE status = 'ACTIVE'")
check("text equals", rows(account, F("status", "equals", "ACTIVE"))[0] == n_active > 0)
check("text does not equal", rows(account, F("status", "does not equal", "ACTIVE"))[0]
      == all_rows(account, "SELECT COUNT(*) FROM core.account WHERE status <> 'ACTIVE'"))
check("contains / starts with / ends with",
      rows(account, F("account_number", "contains", "1"))[0] == all_rows(account, "SELECT COUNT(*) FROM core.account WHERE account_number LIKE '%1%'")
      and rows(account, F("account_number", "starts with", "AC"))[0] == all_rows(account, "SELECT COUNT(*) FROM core.account WHERE account_number LIKE 'AC%'")
      and rows(account, F("account_number", "ends with", "7"))[0] == all_rows(account, "SELECT COUNT(*) FROM core.account WHERE account_number LIKE '%7'"))
check("is one of a list", rows(account, F("status", "is one of", "ACTIVE, CLOSED"))[0]
      == all_rows(account, "SELECT COUNT(*) FROM core.account WHERE status IN ('ACTIVE', 'CLOSED')"))
check("text is empty counts blanks and missing values",
      rows(customer, F("email", "is empty"))[0] == all_rows(customer, "SELECT COUNT(*) FROM core.customer WHERE email IS NULL OR email = ''")
      and rows(customer, F("email", "is not empty"))[0] == all_rows(customer, "SELECT COUNT(*) FROM core.customer WHERE email IS NOT NULL AND email <> ''"))

# a value can never add SQL: quotes, colons, percent signs and underscores mean themselves
with engine.begin() as conn:
    conn.execute(text("CREATE TABLE IF NOT EXISTS core.odd (id INTEGER PRIMARY KEY, name TEXT)"))
    conn.execute(text("DELETE FROM core.odd"))
    for i, v in enumerate(["O'Brien", "a:b", "100%", "x_y", "xay", "[tag]", "plain"], 1):
        conn.execute(text("INSERT INTO core.odd VALUES (:i, :v)"), {"i": i, "v": v})
odd = scan(engine, "BankDemo").table("core.odd")
check("a quote in a value is doubled", rows(odd, F("name", "equals", "O'Brien"))[0] == 1)
check("a colon in a value is not read as a parameter", rows(odd, F("name", "equals", "a:b"))[0] == 1
      and rows(odd, F("name", "contains", ":b"))[0] == 1)
check("% and _ typed by a person mean themselves in contains", rows(odd, F("name", "contains", "%"))[0] == 1
      and rows(odd, F("name", "contains", "x_y"))[0] == 1 and rows(odd, F("name", "starts with", "x_"))[0] == 1)
check("a bracket is a plain letter", rows(odd, F("name", "contains", "[tag]"))[0] == 1)
check("a value that tries to add SQL is only a value",
      rows(odd, F("name", "equals", "x' OR '1'='1"))[0] == 0)
check("a semicolon or a comment in a value is refused by the filter rules",
      any(validate_where(build_where([F("name", "equals", v)], odd, quote)) for v in ("a;b", "a--b", "a/*b")))

# ---- numbers --------------------------------------------------------------------------------------------------
bal = lambda sql: all_rows(account, "SELECT COUNT(*) FROM core.account WHERE " + sql)
check("number comparisons",
      rows(account, F("balance", "is more than", "1000"))[0] == bal("balance > 1000")
      and rows(account, F("balance", "is at least", "1000.50"))[0] == bal("balance >= 1000.50")
      and rows(account, F("balance", "is less than", "0"))[0] == bal("balance < 0")
      and rows(account, F("balance", "is at most", "-5"))[0] == bal("balance <= -5")
      and rows(account, F("customer_id", "equals", "7"))[0] == bal("customer_id = 7"))
check("number is between, is one of", rows(account, F("balance", "is between", "100", "500"))[0] == bal("balance BETWEEN 100 AND 500")
      and rows(account, F("customer_id", "is one of", "1, 2, 3"))[0] == bal("customer_id IN (1, 2, 3)"))
for bad in ("abc", "1,5", "1e400x", "NaN", "Infinity", "1; drop table x"):
    try:
        condition_sql(F("balance", "equals", bad), "decimal")
        check(f"'{bad}' is refused as a number", False)
    except ValueError as why:
        check(f"'{bad}' is refused as a number", "not a number" in str(why), why)
check("an exponent is written out as digits", condition_sql(F("balance", "equals", "1e3"), "decimal") == '"balance" = 1000'
      or condition_sql(F("balance", "equals", "1e3"), "decimal") == "balance = 1000", condition_sql(F("balance", "equals", "1e3"), "decimal"))

# ---- dates ----------------------------------------------------------------------------------------------------
opened = lambda sql: all_rows(account, "SELECT COUNT(*) FROM core.account WHERE " + sql)
check("date comparisons on a date column",
      rows(account, F("opened_on", "is before", "2020-01-01"))[0] == opened("opened_on < '2020-01-01'")
      and rows(account, F("opened_on", "is after", "2020-01-01"))[0] == opened("opened_on > '2020-01-01'")
      and rows(account, F("opened_on", "is on or after", "2020-01-01"))[0] == opened("opened_on >= '2020-01-01'")
      and rows(account, F("opened_on", "is on or before", "2020-01-01"))[0] == opened("opened_on <= '2020-01-01'")
      and rows(account, F("opened_on", "is between", "2019-01-01", "2020-12-31"))[0] == opened("opened_on BETWEEN '2019-01-01' AND '2020-12-31'"))
day = all_rows(txn, "SELECT substr(MIN(txn_date), 1, 10) FROM core.\"transaction\"")
tx = lambda sql: all_rows(txn, "SELECT COUNT(*) FROM core.\"transaction\" WHERE " + sql)
check("a timestamp column: 'is on' means the whole day, 'is after' means the next day on",
      rows(txn, F("txn_date", "is on", day))[0] == tx(f"substr(txn_date, 1, 10) = '{day}'") > 0
      and rows(txn, F("txn_date", "is after", day))[0] == tx(f"substr(txn_date, 1, 10) > '{day}'")
      and rows(txn, F("txn_date", "is on or before", day))[0] == tx(f"substr(txn_date, 1, 10) <= '{day}'")
      and rows(txn, F("txn_date", "is between", day, day))[0] == tx(f"substr(txn_date, 1, 10) = '{day}'"))
for bad in ("yesterday", "2024-13-40", "31/12/2024"):
    try:
        condition_sql(F("opened_on", "is on", bad), "date")
        check(f"'{bad}' is refused as a date", False)
    except ValueError as why:
        check(f"'{bad}' is refused as a date", "not a date" in str(why), why)
try:
    condition_sql(F("opened_on", "is between", "2020-02-01", "2020-01-01"), "date")
    check("a range that ends before it starts is refused", False)
except ValueError:
    check("a range that ends before it starts is refused", True)

# ---- several filters ------------------------------------------------------------------------------------------
n, where = rows(account, F("status", "equals", "ACTIVE"), F("balance", "is more than", "500"), F("account_type", "is empty"))
check("filters are joined with AND, and a filter with OR inside is put in brackets",
      n == bal("status = 'ACTIVE' AND balance > 500 AND (account_type IS NULL OR account_type = '')") and " AND (" in where, where)

# ---- what each database gets ----------------------------------------------------------------------------------
day_f, stamp_f = F("opened_on", "is on", "2024-03-05"), F("txn_date", "is on", "2024-03-05")
check("SQL Server gets the date without dashes, Oracle and Teradata get a DATE literal, PostgreSQL a plain string",
      condition_sql(day_f, "date", str, "mssql") == "opened_on = '20240305'"
      and condition_sql(day_f, "date", str, "oracle") == "opened_on = DATE '2024-03-05'"
      and condition_sql(stamp_f, "timestamp", str, "teradatasql") == "txn_date >= TIMESTAMP '2024-03-05 00:00:00' AND txn_date < TIMESTAMP '2024-03-06 00:00:00'"
      and condition_sql(day_f, "date", str, "postgresql") == "opened_on = '2024-03-05'", condition_sql(stamp_f, "timestamp", str, "teradatasql"))
check("a true/false column is TRUE/FALSE on PostgreSQL and 1/0 elsewhere",
      condition_sql(F("flag", "is true"), "boolean", str, "postgresql") == "flag = TRUE"
      and condition_sql(F("flag", "is false"), "boolean", str, "mssql") == "flag = 0")
check("a column name is quoted by the database's own rules (a reserved word or capitals get quotes)",
      quote("order") == '"order"' and quote("plain") == "plain")

# ---- what is refused ------------------------------------------------------------------------------------------
for f, part in ((F("balance", "contains", "1"), "cannot be used"), (F("status", "equals", ""), "type a value"),
                (F("balance", "is between", "1", ""), "second value"), (F("status", "is one of", " , "), "at least one value")):
    try:
        condition_sql(f, {"balance": "decimal"}.get(f["column"], "string"))
        check(f"refused: {f['op']} with '{f['value']}'", False)
    except ValueError as why:
        check(f"refused: {f['op']} with '{f['value']}'", part in str(why), why)
try:
    condition_sql(F("status", "is one of", ",".join(f"v{i}" for i in range(MAX_LIST + 1))), "string")
    check("a list that is too long is refused", False)
except ValueError:
    check("a list that is too long is refused", True)
check("a filter on a column that is not in the table is a problem",
      filter_problems(account, [F("no_such", "equals", "1")]) == ["filter 1: the column no_such is not in the table"],
      filter_problems(account, [F("no_such", "equals", "1")]))
check("a filter that fits the table is no problem", filter_problems(account, [F("status", "equals", "ACTIVE")]) == [])
check("a filter in words", describe(F("balance", "is between", "1", "9")) == "balance is between 1 and 9"
      and describe(F("email", "is empty")) == "email is empty" and describe(F("status", "equals", "A")) == "status equals A")

# ---- the selection and the job file ---------------------------------------------------------------------------
sel = Selection({"core.account": TablePick("core.account", filters=[F("no_such", "equals", "1")])})
check("the selection reports a filter on a missing column", any("no_such" in p for p in sel.problems(meta)), sel.problems(meta))
good = Selection({"core.account": TablePick("core.account", filters=[F("status", "equals", "ACTIVE")], where="status = 'ACTIVE'")})
again = Selection.from_dict(good.to_dict())
check("the filters survive a save and a load", again.picks["core.account"].filters == good.picks["core.account"].filters
      and again.picks["core.account"].where == "status = 'ACTIVE'" and good.problems(meta) == [], again.picks)
check("a table without filters is saved exactly as before (no new key)",
      "filters" not in Selection({"core.account": TablePick("core.account")}).to_dict()["tables"][0])

failed = [label for label, ok in results if not ok]
for label, ok in results:
    print(("ok   " if ok else "FAIL ") + label)
print(f"\n{len(results) - len(failed)} of {len(results)} checks passed")
raise SystemExit(1 if failed else 0)
