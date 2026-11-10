USE master;
GO
IF NOT EXISTS (SELECT 1 FROM sys.server_principals WHERE name = N'dq_reader')
    CREATE LOGIN dq_reader WITH PASSWORD = N'__READER_PASSWORD__', CHECK_POLICY = OFF;
GO
IF NOT EXISTS (SELECT 1 FROM sys.server_principals WHERE name = N'dq_writer')
    CREATE LOGIN dq_writer WITH PASSWORD = N'__WRITER_PASSWORD__', CHECK_POLICY = OFF;
GO

USE BankDemo;
GO
IF NOT EXISTS (SELECT 1 FROM sys.database_principals WHERE name = N'dq_reader')
    CREATE USER dq_reader FOR LOGIN dq_reader;
GO
IF NOT EXISTS (SELECT 1 FROM sys.database_principals WHERE name = N'dq_writer')
    CREATE USER dq_writer FOR LOGIN dq_writer;
GO

-- dq_reader: reads data and table definitions, changes nothing.
ALTER ROLE db_datareader ADD MEMBER dq_reader;
GRANT VIEW DEFINITION TO dq_reader;
GO

-- dq_writer: owns the dq schema and may create tables, but only inside it.
CREATE SCHEMA dq AUTHORIZATION dq_writer;
GO
GRANT CREATE TABLE TO dq_writer;
GO
