
-- Count the stored rows in each core table
SELECT 'issuer' AS table_name, COUNT(*) AS stored_rows
FROM issuer

UNION ALL
SELECT 'security_master', COUNT(*)
FROM security_master

UNION ALL
SELECT 'price_daily', COUNT(*)
FROM price_daily

UNION ALL
SELECT 'fundamentals_income_statement', COUNT(*)
FROM fundamentals_income_statement

UNION ALL
SELECT 'fundamentals_balance_sheet', COUNT(*)
FROM fundamentals_balance_sheet

UNION ALL
SELECT 'fundamentals_cash_flow', COUNT(*)
FROM fundamentals_cash_flow

UNION ALL
SELECT 'market_index_daily', COUNT(*)
FROM market_index_daily

UNION ALL
SELECT 'ingestion_runs', COUNT(*)
FROM ingestion_runs;


-- --------------------------------------------------
-- NVDA: five stored daily price records
SELECT
    s.current_ticker,
    p.trade_date,
    p.raw_close,
    p.adj_close,
    p.volume
FROM security_master AS s
JOIN price_daily AS p
    ON p.security_id = s.security_id
WHERE s.current_ticker = 'NVDA'
    AND s.exchange = 'NASDAQ'
ORDER BY p.trade_date DESC
LIMIT 5;

-- Database footprint from MySQL metadata-------------------------------------------------------------
SELECT
    ROUND(SUM(data_length) / 1024 / 1024, 2) AS data_mib,
    ROUND(SUM(index_length) / 1024 / 1024, 2) AS index_mib,
    ROUND(
        SUM(data_length + index_length) / 1024 / 1024,
        2
    ) AS total_mib
FROM information_schema.tables
WHERE table_schema = 'dsci551_project_quant'
    AND table_type = 'BASE TABLE';