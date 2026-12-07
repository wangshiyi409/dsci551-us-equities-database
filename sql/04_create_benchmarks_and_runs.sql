USE dsci551_project_quant;

-- 1. Daily market benchmark data
-- Stores ETF benchmarks such as SPY and QQQ,
-- as well as indexes supported by the API.
-- Benchmarks are stored separately from the common-stock/ADR universe.
CREATE TABLE market_index_daily (
    symbol VARCHAR(20)
        CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    trade_date DATE NOT NULL,
    benchmark_name VARCHAR(100) NOT NULL,
    benchmark_type VARCHAR(10) NOT NULL,
    currency CHAR(3) NULL,

    -- Unadjusted prices and original trading volume
    raw_open DECIMAL(38,12) NULL,
    raw_high DECIMAL(38,12) NULL,
    raw_low DECIMAL(38,12) NULL,
    raw_close DECIMAL(38,12) NULL,
    volume BIGINT UNSIGNED NULL,

    -- Adjusted closing price, when available
    adj_close DECIMAL(38,12) NULL,

    -- Source endpoints distinguish different price conventions.
    -- Store endpoint paths only; never store API keys.
    raw_endpoint VARCHAR(100) NULL,
    adj_endpoint VARCHAR(100) NULL,
    raw_fetched_at DATETIME(6) NULL COMMENT 'UTC',
    adj_fetched_at DATETIME(6) NULL COMMENT 'UTC',

    source VARCHAR(30) NOT NULL DEFAULT 'fmp',
    created_at DATETIME(6) NOT NULL
        DEFAULT CURRENT_TIMESTAMP(6),
    updated_at DATETIME(6) NOT NULL
        DEFAULT CURRENT_TIMESTAMP(6)
        ON UPDATE CURRENT_TIMESTAMP(6),

    PRIMARY KEY (symbol, trade_date),

    CONSTRAINT chk_benchmark_type
        CHECK (benchmark_type IN ('etf', 'index')),

    CONSTRAINT chk_benchmark_raw_close
        CHECK (raw_close IS NULL OR raw_close > 0),

    CONSTRAINT chk_benchmark_adj_close
        CHECK (adj_close IS NULL OR adj_close > 0)
) ENGINE = InnoDB;


-- 2. Data acquisition and loading logs
-- Each row represents an independently tracked task,
-- such as downloading AAPL quarterly income statements
-- or loading a local JSON file.
CREATE TABLE ingestion_runs (
    run_id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    task_name VARCHAR(100) NOT NULL,
    endpoint VARCHAR(100) NULL,
    target_table VARCHAR(64) NULL,
    requested_symbols TEXT NULL,

    started_at DATETIME(6) NOT NULL COMMENT 'UTC',
    completed_at DATETIME(6) NULL COMMENT 'UTC',
    status VARCHAR(10) NOT NULL DEFAULT 'running',

    rows_received BIGINT UNSIGNED NOT NULL DEFAULT 0,
    rows_processed BIGINT UNSIGNED NOT NULL DEFAULT 0
        COMMENT 'Validated input rows committed successfully',
    rows_rejected BIGINT UNSIGNED NOT NULL DEFAULT 0,

    input_file VARCHAR(1024) NULL,
    error_message TEXT NULL,

    PRIMARY KEY (run_id),

    CONSTRAINT chk_ingestion_status
        CHECK (
            status IN ('running', 'success', 'partial', 'failed')
        ),

    CONSTRAINT chk_ingestion_times
        CHECK (
            completed_at IS NULL
            OR completed_at >= started_at
        )
) ENGINE = InnoDB;


-- Verify that the database contains eight tables.
SHOW TABLES;

-- Verify that the security-type constraint allows ADRs.
SHOW CREATE TABLE security_master;