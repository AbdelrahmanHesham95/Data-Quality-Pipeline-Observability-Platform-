"""A small copy of BankDemo inside SQLite, built with the same planted defects.

It exists so that the check engine can be tested in seconds with no SQL Server.
SQLite has no schemas, so three in-memory databases are attached under the
names core, ref and lab, which makes "core.customer" work as a table name.
"""
from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import create_engine, event, text
from sqlalchemy.pool import StaticPool

TODAY = date(2026, 10, 1)


def _days(n: int) -> str:
    return (TODAY + timedelta(days=n)).isoformat()


def make_minibank():
    engine = create_engine("sqlite://", poolclass=StaticPool,
                           connect_args={"check_same_thread": False})

    @event.listens_for(engine, "connect")
    def attach(dbapi_connection, _):
        for schema in ("core", "ref", "lab"):
            dbapi_connection.execute(f"ATTACH DATABASE ':memory:' AS {schema}")

    with engine.begin() as c:
        for sql in [
            "CREATE TABLE ref.currency (currency_code CHAR(3) PRIMARY KEY, currency_name TEXT)",
            "CREATE TABLE ref.branch (branch_id INTEGER PRIMARY KEY, branch_name TEXT)",
            "CREATE TABLE core.customer (customer_id INTEGER PRIMARY KEY, national_id TEXT, "
            "full_name TEXT, email TEXT, phone TEXT, birth_date DATE, branch_id INTEGER)",
            "CREATE TABLE core.account (account_id INTEGER PRIMARY KEY, account_number TEXT, "
            "customer_id INTEGER, currency_code CHAR(3), account_type TEXT, status TEXT, "
            "balance DECIMAL(18,2), opened_on DATE)",
            "CREATE TABLE core.\"transaction\" (transaction_id INTEGER PRIMARY KEY, account_id INTEGER, "
            "txn_type TEXT, amount DECIMAL(18,2), txn_date DATETIME, channel TEXT)",
            "CREATE TABLE core.loan (loan_id INTEGER PRIMARY KEY, customer_id INTEGER, "
            "principal DECIMAL(18,2), start_date DATE, end_date DATE, status TEXT)",
            "CREATE TABLE lab.answer_key (check_name TEXT, table_name TEXT, expected_count INTEGER)",
        ]:
            c.execute(text(sql))

        c.execute(text("INSERT INTO ref.currency VALUES ('EGP','Pound'),('USD','Dollar'),"
                       "('EUR','Euro'),('SAR','Riyal')"))
        c.execute(text("INSERT INTO ref.branch VALUES (1,'a'),(2,'b'),(3,'c'),(4,'d'),(5,'e')"))

        customers = []
        for i in range(1, 2001):
            nid = "29" + str((i - 1 if i % 100 == 0 else i) * 7919).zfill(12)[-12:]
            if i % 50 == 0:
                email = None
            elif i % 97 == 0:
                email = f"customer{i}.example.com"
            else:
                email = f"customer{i}@example.com"
            if i % 200 == 0:
                born = None
            elif i % 333 == 0:
                born = "2031-01-01"
            else:
                born = _days(-(7300 + (i * 17) % 18000))
            customers.append((i, nid, f"Customer {i}", email, "010", born, (i % 5) + 1))
        c.execute(text("INSERT INTO core.customer VALUES (:a,:b,:c,:d,:e,:f,:g)"),
                  [dict(zip("abcdefg", r)) for r in customers])

        accounts = []
        for i in range(1, 3001):
            currency = "XXX" if i % 250 == 0 else ["EGP", "EGP", "USD", "EUR"][i % 4]
            status = "UNKNOWN" if i % 300 == 0 else ["ACTIVE", "ACTIVE", "DORMANT"][i % 3]
            amount = ((i * 37) % 100000) / 10
            accounts.append((i, f"ACC{i:010d}", ((i - 1) % 2000) + 1, currency,
                             ["SAVINGS", "CURRENT", "FIXED"][i % 3], status,
                             -amount if i % 400 == 0 else amount, _days(-(i % 3000))))
        c.execute(text("INSERT INTO core.account VALUES (:a,:b,:c,:d,:e,:f,:g,:h)"),
                  [dict(zip("abcdefgh", r)) for r in accounts])

        txns = []
        for i in range(1, 20001):
            account = 900000 + i if i % 499 == 0 else ((i - 1) % 3000) + 1
            base = ((i * 13) % 5000) + 1
            amount = -base if i % 701 == 0 else (0 if i % 1103 == 0 else base)
            when = ("2030-01-01 00:00:00" if i % 1301 == 0 else
                    (date(2026, 10, 1) - timedelta(minutes=(i * 37) % 525600)).isoformat() + " 00:00:00")
            channel = None if i % 97 == 0 else ["ATM", "BRANCH", "ONLINE", "MOBILE"][i % 4]
            txns.append((i, account, ["DEPOSIT", "WITHDRAW", "TRANSFER"][i % 3], amount, when, channel))
        c.execute(text('INSERT INTO core."transaction" VALUES (:a,:b,:c,:d,:e,:f)'),
                  [dict(zip("abcdef", r)) for r in txns])

        loans = []
        for i in range(1, 801):
            start = -(i % 1500)
            end = start - 30 if i % 151 == 0 else 1825 + start
            loans.append((i, 500000 + i if i % 101 == 0 else i, 10000 + (i * 1237) % 90000,
                          _days(start), _days(end), ["ACTIVE", "CLOSED", "DEFAULT"][i % 3]))
        c.execute(text("INSERT INTO core.loan VALUES (:a,:b,:c,:d,:e,:f)"),
                  [dict(zip("abcdef", r)) for r in loans])

        c.execute(text("""INSERT INTO lab.answer_key VALUES
            ('duplicate_national_id','core.customer',20),('null_email','core.customer',40),
            ('invalid_email_format','core.customer',20),('null_birth_date','core.customer',10),
            ('future_birth_date','core.customer',6),('unknown_currency_code','core.account',12),
            ('unknown_status','core.account',10),('negative_balance','core.account',7),
            ('orphan_account_id','core.transaction',40),('negative_amount','core.transaction',28),
            ('zero_amount','core.transaction',18),('future_txn_date','core.transaction',15),
            ('null_channel','core.transaction',206),('orphan_customer_id','core.loan',7),
            ('end_before_start','core.loan',5)"""))
    return engine
