USE dsci551_project_quant;

CREATE TABLE issuer (
    issuer_id INT UNSIGNED NOT NULL AUTO_INCREMENT,
    cik CHAR(10) CHARACTER SET ascii COLLATE ascii_bin NULL,
    issuer_name VARCHAR(255) NOT NULL,
    country CHAR(2) NULL,
    sector VARCHAR(100) NULL,
    industry VARCHAR(150) NULL,

    created_at DATETIME(6) NOT NULL
        DEFAULT CURRENT_TIMESTAMP(6),
    updated_at DATETIME(6) NOT NULL
        DEFAULT CURRENT_TIMESTAMP(6)
        ON UPDATE CURRENT_TIMESTAMP(6),

    PRIMARY KEY (issuer_id),
    UNIQUE KEY uq_issuer_cik (cik),

    CONSTRAINT chk_issuer_cik
        CHECK (cik IS NULL OR cik REGEXP '^[0-9]{10}$')
) ENGINE = InnoDB;


CREATE TABLE security_master (
    security_id INT UNSIGNED NOT NULL AUTO_INCREMENT,
    issuer_id INT UNSIGNED NOT NULL,

    current_ticker VARCHAR(20)
        CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    isin VARCHAR(12)
        CHARACTER SET ascii COLLATE ascii_bin NULL,

    exchange VARCHAR(20) NOT NULL,
    security_type VARCHAR(20) NOT NULL,
    currency CHAR(3) NULL,
    status VARCHAR(10) NOT NULL,
    ipo_date DATE NULL,

    created_at DATETIME(6) NOT NULL
        DEFAULT CURRENT_TIMESTAMP(6),
    updated_at DATETIME(6) NOT NULL
        DEFAULT CURRENT_TIMESTAMP(6)
        ON UPDATE CURRENT_TIMESTAMP(6),

    PRIMARY KEY (security_id),
    UNIQUE KEY uq_security_exchange_ticker
        (exchange, current_ticker),
    KEY idx_security_issuer (issuer_id),

    CONSTRAINT fk_security_issuer
        FOREIGN KEY (issuer_id)
        REFERENCES issuer (issuer_id)
        ON DELETE RESTRICT
        ON UPDATE RESTRICT,

    CONSTRAINT chk_security_type
        CHECK (security_type IN ('common_stock', 'adr')),

    CONSTRAINT chk_security_status
        CHECK (status IN ('active', 'delisted'))
) ENGINE = InnoDB;


-- 验证两张表是否建成
SHOW TABLES;