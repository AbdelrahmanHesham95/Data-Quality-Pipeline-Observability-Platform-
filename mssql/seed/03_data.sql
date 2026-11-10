USE BankDemo;
GO
SET NOCOUNT ON;
GO

INSERT INTO ref.currency (currency_code, currency_name) VALUES
    ('EGP', N'Egyptian Pound'), ('USD', N'US Dollar'), ('EUR', N'Euro'), ('SAR', N'Saudi Riyal');

INSERT INTO ref.branch (branch_id, branch_name, city, opened_on) VALUES
    (1, N'Cairo Main', N'Cairo', '2005-03-01'),
    (2, N'Alexandria', N'Alexandria', '2008-06-15'),
    (3, N'Giza', N'Giza', '2012-09-01'),
    (4, N'Mansoura', N'Mansoura', '2015-01-20'),
    (5, N'Aswan', N'Aswan', '2018-11-05');
GO

-- 2000 customers. Planted defects (all rules are deterministic):
--   every 100th customer reuses the previous customer's national_id
--   every 50th has no email; every 97th has an email without "@"
--   every 200th has no birth date; every 333rd has a birth date in 2031
WITH n AS (
    SELECT TOP (2000) CAST(ROW_NUMBER() OVER (ORDER BY (SELECT NULL)) AS INT) AS i
    FROM sys.all_objects AS a CROSS JOIN sys.all_objects AS b
)
INSERT INTO core.customer (customer_id, national_id, full_name, email, phone, birth_date, branch_id, created_at)
SELECT
    i,
    '29' + RIGHT('000000000000' + CAST(CASE WHEN i % 100 = 0 THEN i - 1 ELSE i END * 7919 AS VARCHAR(12)), 12),
    N'Customer ' + CAST(i AS NVARCHAR(10)),
    CASE WHEN i % 50 = 0 THEN NULL
         WHEN i % 97 = 0 THEN 'customer' + CAST(i AS VARCHAR(10)) + '.example.com'
         ELSE 'customer' + CAST(i AS VARCHAR(10)) + '@example.com' END,
    '01' + RIGHT('000000000' + CAST(i * 104729 AS VARCHAR(12)), 9),
    CASE WHEN i % 200 = 0 THEN NULL
         WHEN i % 333 = 0 THEN CAST('2031-01-01' AS DATE)
         ELSE DATEADD(DAY, -(7300 + (i * 17) % 18000), CAST('2026-10-01' AS DATE)) END,
    (i % 5) + 1,
    DATEADD(DAY, -(i % 2000), CAST('2026-10-01' AS DATETIME2(0)))
FROM n;
GO

-- 3000 accounts. Planted defects:
--   every 250th has currency 'XXX' (not in ref.currency; no foreign key exists)
--   every 300th has status 'UNKNOWN'; every 400th has a negative balance
WITH n AS (
    SELECT TOP (3000) CAST(ROW_NUMBER() OVER (ORDER BY (SELECT NULL)) AS INT) AS i
    FROM sys.all_objects AS a CROSS JOIN sys.all_objects AS b
)
INSERT INTO core.account (account_id, account_number, customer_id, currency_code, account_type, status, balance, opened_on)
SELECT
    i,
    'ACC' + RIGHT('0000000000' + CAST(i AS VARCHAR(10)), 10),
    ((i - 1) % 2000) + 1,
    CASE WHEN i % 250 = 0 THEN 'XXX' ELSE CHOOSE((i % 4) + 1, 'EGP', 'EGP', 'USD', 'EUR') END,
    CHOOSE((i % 3) + 1, 'SAVINGS', 'CURRENT', 'FIXED'),
    CASE WHEN i % 300 = 0 THEN 'UNKNOWN' ELSE CHOOSE((i % 3) + 1, 'ACTIVE', 'ACTIVE', 'DORMANT') END,
    CASE WHEN i % 400 = 0 THEN -CAST((i * 37) % 100000 AS DECIMAL(18,2)) / 10
         ELSE CAST((i * 37) % 100000 AS DECIMAL(18,2)) / 10 END,
    DATEADD(DAY, -(i % 3000), CAST('2026-10-01' AS DATE))
FROM n;
GO

-- 20000 transactions. Planted defects:
--   every 499th points at an account that does not exist (no foreign key exists)
--   every 701st has a negative amount; every 1103rd has a zero amount
--   every 1301st is dated 2030; every 97th has no channel
WITH n AS (
    SELECT TOP (20000) CAST(ROW_NUMBER() OVER (ORDER BY (SELECT NULL)) AS INT) AS i
    FROM sys.all_objects AS a CROSS JOIN sys.all_objects AS b
)
INSERT INTO core.[transaction] (transaction_id, account_id, txn_type, amount, txn_date, channel)
SELECT
    i,
    CASE WHEN i % 499 = 0 THEN 900000 + i ELSE ((i - 1) % 3000) + 1 END,
    CHOOSE((i % 3) + 1, 'DEPOSIT', 'WITHDRAW', 'TRANSFER'),
    CASE WHEN i % 701 = 0 THEN -CAST(((i * 13) % 5000) + 1 AS DECIMAL(18,2))
         WHEN i % 1103 = 0 THEN CAST(0 AS DECIMAL(18,2))
         ELSE CAST(((i * 13) % 5000) + 1 AS DECIMAL(18,2)) END,
    CASE WHEN i % 1301 = 0 THEN CAST('2030-01-01' AS DATETIME2(0))
         ELSE DATEADD(MINUTE, -((i * 37) % 525600), CAST('2026-10-01' AS DATETIME2(0))) END,
    CASE WHEN i % 97 = 0 THEN NULL ELSE CHOOSE((i % 4) + 1, 'ATM', 'BRANCH', 'ONLINE', 'MOBILE') END
FROM n;
GO

-- 800 loans. Planted defects:
--   every 101st points at a customer that does not exist (no foreign key exists)
--   every 151st ends before it starts
WITH n AS (
    SELECT TOP (800) CAST(ROW_NUMBER() OVER (ORDER BY (SELECT NULL)) AS INT) AS i
    FROM sys.all_objects AS a CROSS JOIN sys.all_objects AS b
)
INSERT INTO core.loan (loan_id, customer_id, principal, interest_rate, start_date, end_date, status)
SELECT
    i,
    CASE WHEN i % 101 = 0 THEN 500000 + i ELSE i END,
    CAST(((i * 1237) % 90000) + 10000 AS DECIMAL(18,2)),
    CAST(8 + (i % 11) AS DECIMAL(5,2)),
    DATEADD(DAY, -(i % 1500), CAST('2026-10-01' AS DATE)),
    CASE WHEN i % 151 = 0 THEN DATEADD(DAY, -(i % 1500) - 30, CAST('2026-10-01' AS DATE))
         ELSE DATEADD(DAY, 1825 - (i % 1500), CAST('2026-10-01' AS DATE)) END,
    CHOOSE((i % 3) + 1, 'ACTIVE', 'CLOSED', 'DEFAULT')
FROM n;
GO

-- The answer key: how many rows of each defect were planted.
INSERT INTO lab.answer_key (check_name, table_name, expected_count) VALUES
    ('duplicate_national_id',  'core.customer',    20),
    ('null_email',             'core.customer',    40),
    ('invalid_email_format',   'core.customer',    20),
    ('null_birth_date',        'core.customer',    10),
    ('future_birth_date',      'core.customer',     6),
    ('unknown_currency_code',  'core.account',     12),
    ('unknown_status',         'core.account',     10),
    ('negative_balance',       'core.account',      7),
    ('orphan_account_id',      'core.transaction', 40),
    ('negative_amount',        'core.transaction', 28),
    ('zero_amount',            'core.transaction', 18),
    ('future_txn_date',        'core.transaction', 15),
    ('null_channel',           'core.transaction', 206),
    ('orphan_customer_id',     'core.loan',         7),
    ('end_before_start',       'core.loan',         5);
GO
