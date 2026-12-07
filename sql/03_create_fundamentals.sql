USE dsci551_project_quant;

-- 1. Income Statement
CREATE TABLE fundamentals_income_statement (
    income_id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    issuer_id INT UNSIGNED NOT NULL,

    fiscal_year SMALLINT UNSIGNED NOT NULL,
    period VARCHAR(2) NOT NULL,
    period_end_date DATE NOT NULL,
    reported_currency CHAR(3) NULL,

    filing_date DATE NULL,
    accepted_date DATETIME NULL
        COMMENT 'Source timestamp; timezone not yet verified',

    revenue DECIMAL(38,6) NULL,
    cost_of_revenue DECIMAL(38,6) NULL,
    gross_profit DECIMAL(38,6) NULL,
    operating_income DECIMAL(38,6) NULL,
    net_income DECIMAL(38,6) NULL,
    eps_diluted DECIMAL(28,10) NULL,
    weighted_average_shs_out DECIMAL(38,6) NULL,
    weighted_average_shs_out_dil DECIMAL(38,6) NULL,

    source VARCHAR(30) NOT NULL DEFAULT 'fmp',
    fetched_at DATETIME(6) NOT NULL COMMENT 'UTC',
    created_at DATETIME(6) NOT NULL
        DEFAULT CURRENT_TIMESTAMP(6),
    updated_at DATETIME(6) NOT NULL
        DEFAULT CURRENT_TIMESTAMP(6)
        ON UPDATE CURRENT_TIMESTAMP(6),

    PRIMARY KEY (income_id),
    UNIQUE KEY uq_income_issuer_year_period
        (issuer_id, fiscal_year, period),

    CONSTRAINT fk_income_issuer
        FOREIGN KEY (issuer_id)
        REFERENCES issuer (issuer_id)
        ON DELETE RESTRICT ON UPDATE RESTRICT,

    CONSTRAINT chk_income_period
        CHECK (period IN ('FY', 'Q1', 'Q2', 'Q3', 'Q4'))
) ENGINE = InnoDB;


-- 2. Balance Sheet
CREATE TABLE fundamentals_balance_sheet (
    balance_id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    issuer_id INT UNSIGNED NOT NULL,

    fiscal_year SMALLINT UNSIGNED NOT NULL,
    period VARCHAR(2) NOT NULL,
    period_end_date DATE NOT NULL,
    reported_currency CHAR(3) NULL,

    filing_date DATE NULL,
    accepted_date DATETIME NULL
        COMMENT 'Source timestamp; timezone not yet verified',

    cash_and_cash_equivalents DECIMAL(38,6) NULL,
    total_current_assets DECIMAL(38,6) NULL,
    total_assets DECIMAL(38,6) NULL,
    total_current_liabilities DECIMAL(38,6) NULL,
    total_debt DECIMAL(38,6) NULL,
    total_liabilities DECIMAL(38,6) NULL,
    total_stockholders_equity DECIMAL(38,6) NULL,
    total_equity DECIMAL(38,6) NULL,
    total_liabilities_and_total_equity DECIMAL(38,6) NULL,

    source VARCHAR(30) NOT NULL DEFAULT 'fmp',
    fetched_at DATETIME(6) NOT NULL COMMENT 'UTC',
    created_at DATETIME(6) NOT NULL
        DEFAULT CURRENT_TIMESTAMP(6),
    updated_at DATETIME(6) NOT NULL
        DEFAULT CURRENT_TIMESTAMP(6)
        ON UPDATE CURRENT_TIMESTAMP(6),

    PRIMARY KEY (balance_id),
    UNIQUE KEY uq_balance_issuer_year_period
        (issuer_id, fiscal_year, period),

    CONSTRAINT fk_balance_issuer
        FOREIGN KEY (issuer_id)
        REFERENCES issuer (issuer_id)
        ON DELETE RESTRICT ON UPDATE RESTRICT,

    CONSTRAINT chk_balance_period
        CHECK (period IN ('FY', 'Q1', 'Q2', 'Q3', 'Q4'))
) ENGINE = InnoDB;


-- 3. Cash Flow Statement
CREATE TABLE fundamentals_cash_flow (
    cashflow_id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    issuer_id INT UNSIGNED NOT NULL,

    fiscal_year SMALLINT UNSIGNED NOT NULL,
    period VARCHAR(2) NOT NULL,
    period_end_date DATE NOT NULL,
    reported_currency CHAR(3) NULL,

    filing_date DATE NULL,
    accepted_date DATETIME NULL
        COMMENT 'Source timestamp; timezone not yet verified',

    net_income DECIMAL(38,6) NULL,
    operating_cash_flow DECIMAL(38,6) NULL,
    capital_expenditure DECIMAL(38,6) NULL
        COMMENT 'Preserve source sign; typically negative',
    free_cash_flow DECIMAL(38,6) NULL,
    investing_cash_flow DECIMAL(38,6) NULL,
    financing_cash_flow DECIMAL(38,6) NULL,
    net_change_in_cash DECIMAL(38,6) NULL,
    cash_at_beginning_of_period DECIMAL(38,6) NULL,
    cash_at_end_of_period DECIMAL(38,6) NULL,

    source VARCHAR(30) NOT NULL DEFAULT 'fmp',
    fetched_at DATETIME(6) NOT NULL COMMENT 'UTC',
    created_at DATETIME(6) NOT NULL
        DEFAULT CURRENT_TIMESTAMP(6),
    updated_at DATETIME(6) NOT NULL
        DEFAULT CURRENT_TIMESTAMP(6)
        ON UPDATE CURRENT_TIMESTAMP(6),

    PRIMARY KEY (cashflow_id),
    UNIQUE KEY uq_cashflow_issuer_year_period
        (issuer_id, fiscal_year, period),

    CONSTRAINT fk_cashflow_issuer
        FOREIGN KEY (issuer_id)
        REFERENCES issuer (issuer_id)
        ON DELETE RESTRICT ON UPDATE RESTRICT,

    CONSTRAINT chk_cashflow_period
        CHECK (period IN ('FY', 'Q1', 'Q2', 'Q3', 'Q4'))
) ENGINE = InnoDB;



SHOW TABLES;