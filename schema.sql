CREATE DATABASE IF NOT EXISTS smart_recloser
  CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

USE smart_recloser;

CREATE TABLE IF NOT EXISTS config_global (
    config_key   VARCHAR(64)  NOT NULL PRIMARY KEY,
    config_value TEXT         NOT NULL
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS stations (
    station_id    VARCHAR(32)  NOT NULL PRIMARY KEY,
    station_type  ENUM('production', 'test', 'rework') NOT NULL,
    label         VARCHAR(128) NOT NULL,
    port_com      VARCHAR(32)  DEFAULT NULL,
    baud          INT          NOT NULL DEFAULT 115200,
    flash_timeout INT          NOT NULL DEFAULT 30,
    testeur       VARCHAR(128) DEFAULT NULL,
    active        TINYINT(1)   NOT NULL DEFAULT 1,
    created_at    DATETIME     NOT NULL,
    updated_at    DATETIME     NOT NULL
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS sn_table (
    sn         VARCHAR(32)  NOT NULL PRIMARY KEY,
    status     VARCHAR(16)  NOT NULL,
    locked     TINYINT(1)   NOT NULL DEFAULT 0,
    attempts   INT          NOT NULL DEFAULT 0,
    created_at DATETIME     NOT NULL,
    updated_at DATETIME     NOT NULL
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS sn_counter (
    id       INT NOT NULL PRIMARY KEY,
    year_yy  INT NOT NULL,
    week     INT NOT NULL,
    counter  INT NOT NULL DEFAULT 1,
    CONSTRAINT chk_sn_counter_id CHECK (id = 1)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS sn_history (
    id          INT AUTO_INCREMENT PRIMARY KEY,
    sn          VARCHAR(32) NOT NULL,
    action      VARCHAR(32) NOT NULL,
    from_status VARCHAR(16) DEFAULT NULL,
    to_status   VARCHAR(16) DEFAULT NULL,
    success     TINYINT(1)  NOT NULL,
    details     TEXT        DEFAULT NULL,
    operator    VARCHAR(128) DEFAULT NULL,
    timestamp   DATETIME    NOT NULL,
    INDEX idx_sn_history_sn (sn)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS test_reports (
    id            INT AUTO_INCREMENT PRIMARY KEY,
    sn            VARCHAR(32) NOT NULL,
    result        VARCHAR(8)  NOT NULL,
    operator      VARCHAR(128) DEFAULT NULL,
    station       VARCHAR(32)  DEFAULT NULL,
    defect_code   VARCHAR(255) DEFAULT NULL,
    defect_detail TEXT         DEFAULT NULL,
    notes         TEXT         DEFAULT NULL,
    timestamp     DATETIME     NOT NULL,
    INDEX idx_test_reports_sn (sn)
) ENGINE=InnoDB;
