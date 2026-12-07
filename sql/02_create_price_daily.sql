USE dsci551_project_quant;

CREATE TABLE price_daily (
    price_id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    security_id INT UNSIGNED NOT NULL,
    trade_date DATE NOT NULL,

    -- 未复权价格：来自 non-split-adjusted 接口
    raw_open DECIMAL(38,12) NULL,
    raw_high DECIMAL(38,12) NULL,
    raw_low DECIMAL(38,12) NULL,
    raw_close DECIMAL(38,12) NULL,

    -- 调整价格：来自 dividend-adjusted 接口
    adj_open DECIMAL(38,12) NULL,
    adj_high DECIMAL(38,12) NULL,
    adj_low DECIMAL(38,12) NULL,price_daily
    adj_close DECIMAL(38,12) NULL,

    -- 两种成交量明确分开，避免混用
    volume BIGINT UNSIGNED NULL
        COMMENT 'Original volume from non-split-adjusted endpoint',
    adj_volume BIGINT UNSIGNED NULL
        COMMENT 'Adjusted volume from dividend-adjusted endpoint',

    source VARCHAR(30) NOT NULL DEFAULT 'fmp',

    -- 分别记录两种数据的获取时间
    raw_fetched_at DATETIME(6) NULL COMMENT 'UTC',
    adj_fetched_at DATETIME(6) NULL COMMENT 'UTC',

    created_at DATETIME(6) NOT NULL
        DEFAULT CURRENT_TIMESTAMP(6),
    updated_at DATETIME(6) NOT NULL
        DEFAULT CURRENT_TIMESTAMP(6)
        ON UPDATE CURRENT_TIMESTAMP(6),

    PRIMARY KEY (price_id),

    -- The same security can only have one row on the same day.
    UNIQUE KEY uq_price_security_date
        (security_id, trade_date),

    CONSTRAINT fk_price_security
        FOREIGN KEY (security_id)
        REFERENCES security_master (security_id)
        ON DELETE RESTRICT
        ON UPDATE RESTRICT,

    CONSTRAINT chk_price_raw_close
        CHECK (raw_close IS NULL OR raw_close > 0),

    CONSTRAINT chk_price_adj_close
        CHECK (adj_close IS NULL OR adj_close > 0)

) ENGINE = InnoDB;


-- 检查建表结果
SHOW TABLES;

SHOW CREATE TABLE price_daily;