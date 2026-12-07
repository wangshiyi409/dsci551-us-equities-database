-- Inspect existing indexes
SHOW INDEX FROM price_daily;

USE dsci551_project_quant;

-- Create an empty experimental table
CREATE TABLE price_daily_experiment LIKE price_daily;

-- Keep only the primary key for the baseline
ALTER TABLE price_daily_experiment
DROP INDEX uq_price_security_date;

-- Verify the baseline indexes
SHOW INDEX FROM price_daily_experiment;
-- -----------------------------------------------------------------------------------------------------
-- Copy all price records into the experimental table
INSERT INTO price_daily_experiment
SELECT *
FROM price_daily;

COMMIT;

-- Compare the row counts
SELECT 'price_daily' AS table_name, COUNT(*) AS row_count
FROM price_daily

UNION ALL

SELECT 'price_daily_experiment', COUNT(*)
FROM price_daily_experiment;
-- Plan A ---------When there is only a primary key, query the price of NVDA for one month.--------------------------------------------------------------------------------------------------------------------
-- step1：Fix the query object and confirm the index.
-- Find the security ID for NVDA
SET @test_security_id = (
    SELECT security_id
    FROM security_master
    WHERE current_ticker = 'NVDA'
      AND exchange = 'NASDAQ'
      AND in_universe = 1
);

-- Verify the selected security
SELECT @test_security_id AS test_security_id;

-- Verify the baseline indexes
SHOW INDEX FROM price_daily_experiment;

-- step 2-------------------
EXPLAIN
SELECT trade_date, adj_close, volume
FROM price_daily_experiment
WHERE security_id = @test_security_id
  AND trade_date BETWEEN '2026-10-01' AND '2026-10-31'
ORDER BY trade_date;

-- step 3：================================
-- Warm up and inspect the query results
SELECT trade_date, adj_close, volume
FROM price_daily_experiment
WHERE security_id = @test_security_id
  AND trade_date BETWEEN '2026-10-01' AND '2026-10-31'
ORDER BY trade_date;

-- step 4：
-- Execute the query and report actual plan timings
EXPLAIN ANALYZE
SELECT trade_date, adj_close, volume
FROM price_daily_experiment
WHERE security_id = @test_security_id
  AND trade_date BETWEEN '2026-10-01' AND '2026-10-31'
ORDER BY trade_date;


-- Plan B--------------------------------------------------------------------------------------------------------------------------
-- Step 1: Build the index, which is executed only once.
-- Add a secondary index on security_id
CREATE INDEX idx_exp_security
ON price_daily_experiment (security_id);

-- Verify the indexes
SHOW INDEX FROM price_daily_experiment;

-- Step 2: Check the new execution plan.

-- Set the same security used in Experiment A
SET @test_security_id = 2;

-- Inspect the plan with the single-column index
EXPLAIN
SELECT trade_date, adj_close, volume
FROM price_daily_experiment
WHERE security_id = @test_security_id
  AND trade_date BETWEEN '2026-10-01' AND '2026-10-31'
ORDER BY trade_date;

-- Step 3: Warm up once and check the results at the same time.
-- Warm up and verify that the results are unchanged
SELECT trade_date, adj_close, volume
FROM price_daily_experiment
WHERE security_id = @test_security_id
  AND trade_date BETWEEN '2026-10-01' AND '2026-10-31'
ORDER BY trade_date;

-- Step 4: Run the following section three times separately.
-- Measure execution with the single-column index
EXPLAIN ANALYZE
SELECT trade_date, adj_close, volume
FROM price_daily_experiment
WHERE security_id = @test_security_id
  AND trade_date BETWEEN '2026-10-01' AND '2026-10-31'
ORDER BY trade_date;

-- Design C: a composite index on (security_id, trade_date).-----------------------------------------------------------------------------------
-- Step 1: Replace B’s index with C’s index---------------------------------------
-- Keep the same test security
SET @test_security_id = 2;

-- Replace the single-column index with a composite index
ALTER TABLE price_daily_experiment
    -- DROP INDEX idx_exp_security,
    DROP INDEX idx_exp_date_security,
    ADD INDEX idx_exp_security_date (security_id, trade_date);

-- Verify the index configuration
SHOW INDEX FROM price_daily_experiment;

-- Step 2: Check the execution plan----------------------------
-- Inspect the plan with the composite index
EXPLAIN
SELECT trade_date, adj_close, volume
FROM price_daily_experiment
WHERE security_id = @test_security_id
  AND trade_date BETWEEN '2026-10-01' AND '2026-10-31'
ORDER BY trade_date;

-- Step 3: Run one warm-up query---------------
-- Warm up the query before measuring
SELECT trade_date, adj_close, volume
FROM price_daily_experiment
WHERE security_id = @test_security_id
  AND trade_date BETWEEN '2026-10-01' AND '2026-10-31'
ORDER BY trade_date;

-- Step 4: Measure execution time three times
-- Run this statement three times and save each output
EXPLAIN ANALYZE
SELECT trade_date, adj_close, volume
FROM price_daily_experiment
WHERE security_id = @test_security_id
  AND trade_date BETWEEN '2026-10-01' AND '2026-10-31'
ORDER BY trade_date;


-- Design D: a composite index on (trade_date, security_id). -------------------------------------------------
-- Reverse the column order of the composite index
ALTER TABLE price_daily_experiment
    DROP INDEX idx_exp_security_date,
    ADD INDEX idx_exp_date_security (trade_date, security_id);

-- Verify the index configuration
SHOW INDEX FROM price_daily_experiment;


-- Step 2: Check the execution plan
-- Inspect the plan with the date-first composite index
EXPLAIN
SELECT trade_date, adj_close, volume
FROM price_daily_experiment
WHERE security_id = @test_security_id
  AND trade_date BETWEEN '2026-10-01' AND '2026-10-31'
ORDER BY trade_date;

-- Step 3: Run the warm-up once
-- Warm up the query before measuring
SELECT trade_date, adj_close, volume
FROM price_daily_experiment
WHERE security_id = @test_security_id
  AND trade_date BETWEEN '2026-10-01' AND '2026-10-31'
ORDER BY trade_date;

-- Step 4: Run this statement three times
-- Run three times and save each complete output
EXPLAIN ANALYZE
SELECT trade_date, adj_close, volume
FROM price_daily_experiment
WHERE security_id = @test_security_id
  AND trade_date BETWEEN '2026-10-01' AND '2026-10-31'
ORDER BY trade_date;