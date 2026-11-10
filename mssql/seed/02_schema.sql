USE BankDemo;
GO
CREATE SCHEMA ref;
GO
CREATE SCHEMA core;
GO
CREATE SCHEMA lab;
GO

CREATE TABLE ref.branch (
    branch_id   INT           NOT NULL CONSTRAINT PK_branch PRIMARY KEY,
    branch_name NVARCHAR(100) NOT NULL,
    city        NVARCHAR(60)  NOT NULL,
    opened_on   DATE          NOT NULL
);

CREATE TABLE ref.currency (
    currency_code CHAR(3)      NOT NULL CONSTRAINT PK_currency PRIMARY KEY,
    currency_name NVARCHAR(50) NOT NULL
);

CREATE TABLE core.customer (
    customer_id INT           NOT NULL CONSTRAINT PK_customer PRIMARY KEY,
    national_id VARCHAR(14)   NULL,
    full_name   NVARCHAR(120) NOT NULL,
    email       VARCHAR(120)  NULL,
    phone       VARCHAR(20)   NULL,
    birth_date  DATE          NULL,
    branch_id   INT           NOT NULL
                CONSTRAINT FK_customer_branch REFERENCES ref.branch (branch_id),
    created_at  DATETIME2(0)  NOT NULL CONSTRAINT DF_customer_created DEFAULT SYSDATETIME()
);

CREATE TABLE core.account (
    account_id     INT           NOT NULL CONSTRAINT PK_account PRIMARY KEY,
    account_number VARCHAR(20)   NOT NULL CONSTRAINT UQ_account_number UNIQUE,
    customer_id    INT           NOT NULL
                   CONSTRAINT FK_account_customer REFERENCES core.customer (customer_id),
    currency_code  CHAR(3)       NOT NULL,   -- no foreign key on purpose
    account_type   VARCHAR(10)   NOT NULL
                   CONSTRAINT CK_account_type CHECK (account_type IN ('SAVINGS', 'CURRENT', 'FIXED')),
    status         VARCHAR(10)   NOT NULL,
    balance        DECIMAL(18,2) NOT NULL,
    opened_on      DATE          NOT NULL
);

CREATE TABLE core.[transaction] (
    transaction_id BIGINT        NOT NULL CONSTRAINT PK_transaction PRIMARY KEY,
    account_id     INT           NOT NULL,   -- no foreign key on purpose
    txn_type       VARCHAR(10)   NOT NULL,
    amount         DECIMAL(18,2) NOT NULL,
    txn_date       DATETIME2(0)  NOT NULL,
    channel        VARCHAR(10)   NULL
);

CREATE TABLE core.loan (
    loan_id       INT           NOT NULL CONSTRAINT PK_loan PRIMARY KEY,
    customer_id   INT           NOT NULL,    -- no foreign key on purpose
    principal     DECIMAL(18,2) NOT NULL,
    interest_rate DECIMAL(5,2)  NOT NULL,
    start_date    DATE          NOT NULL,
    end_date      DATE          NULL,
    status        VARCHAR(10)   NOT NULL
);

CREATE TABLE lab.answer_key (
    check_name     VARCHAR(40) NOT NULL,
    table_name     VARCHAR(40) NOT NULL,
    expected_count INT         NOT NULL
);

CREATE INDEX IX_transaction_account_date ON core.[transaction] (account_id, txn_date);
CREATE INDEX IX_account_customer ON core.account (customer_id);
CREATE INDEX IX_loan_customer ON core.loan (customer_id);
GO

CREATE VIEW core.v_account_summary AS
SELECT a.account_id, a.account_number, c.full_name, a.currency_code, a.balance, a.status
FROM core.account AS a
JOIN core.customer AS c ON c.customer_id = a.customer_id;
GO

CREATE SEQUENCE core.seq_reference AS BIGINT START WITH 1000 INCREMENT BY 1;
GO

CREATE PROCEDURE core.usp_close_account @account_id INT
AS
BEGIN
    SET NOCOUNT ON;
    UPDATE core.account SET status = 'CLOSED' WHERE account_id = @account_id;
END
GO

CREATE TRIGGER core.trg_account_update ON core.account
AFTER UPDATE
AS
BEGIN
    SET NOCOUNT ON;
    -- Placeholder: a real bank would write an audit row here.
    DECLARE @changed INT = (SELECT COUNT(*) FROM inserted);
END
GO

EXEC sys.sp_addextendedproperty @name = N'MS_Description', @value = N'One row per bank customer',
    @level0type = N'SCHEMA', @level0name = N'core', @level1type = N'TABLE', @level1name = N'customer';
EXEC sys.sp_addextendedproperty @name = N'MS_Description', @value = N'Government national ID, 14 digits',
    @level0type = N'SCHEMA', @level0name = N'core', @level1type = N'TABLE', @level1name = N'customer',
    @level2type = N'COLUMN', @level2name = N'national_id';
EXEC sys.sp_addextendedproperty @name = N'MS_Description', @value = N'One row per account',
    @level0type = N'SCHEMA', @level0name = N'core', @level1type = N'TABLE', @level1name = N'account';
GO
