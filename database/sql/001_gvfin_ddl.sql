-- ============================================================================
-- GVFin_Dashboards Baseline DDL
-- Isolated Schema: gvfin (does not modify TrackFolio's market / portfolio schemas)
-- ============================================================================

CREATE SCHEMA IF NOT EXISTS gvfin;

-- ============================================================================
-- 1. Screener Market Cap & Share Count Reference
-- ============================================================================
CREATE TABLE IF NOT EXISTS gvfin.company_mcap (
    isin                VARCHAR(12) PRIMARY KEY,
    bse_code            VARCHAR(20),
    nse_code            VARCHAR(50),
    company_name        TEXT NOT NULL,
    industry_group      TEXT,
    mcap_cr             NUMERIC(14, 2) NOT NULL DEFAULT 0,
    ref_price           NUMERIC(12, 2),
    shares_cr           NUMERIC(14, 4),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_gvfin_mcap_bse_code ON gvfin.company_mcap (bse_code);
CREATE INDEX IF NOT EXISTS idx_gvfin_mcap_nse_code ON gvfin.company_mcap (nse_code);

-- ============================================================================
-- 2. SEBI PIT Insider Trading Filings (NSE XBRL)
-- ============================================================================
CREATE TABLE IF NOT EXISTS gvfin.pit_filings (
    id                  BIGSERIAL PRIMARY KEY,

    -- Natural composite deduplication key
    xml_file            TEXT NOT NULL,
    disclosure_ref      VARCHAR(30) NOT NULL,

    -- Filing & Revision tracking
    app_id              VARCHAR(20),
    prev_app_id         VARCHAR(20),
    is_superseded       BOOLEAN NOT NULL DEFAULT FALSE,

    -- Company identifiers (aligned with gvfin.company_mcap; no FK lock-in)
    isin                VARCHAR(12),
    bse_code            VARCHAR(20),
    nse_code            VARCHAR(50),
    company_name        TEXT NOT NULL,

    -- Insider & Transaction details
    person_name         TEXT NOT NULL,
    person_category     TEXT,
    security_type       TEXT DEFAULT 'Equity',
    txn_type            VARCHAR(40) NOT NULL,
    mode_of_acq         TEXT,
    qty                 BIGINT NOT NULL DEFAULT 0,
    value_rs            NUMERIC(20, 2) NOT NULL DEFAULT 0,

    -- Dates
    from_date           DATE,
    to_date             DATE,
    reported_date       DATE,

    -- Source metadata
    fetched_at          TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,

    CONSTRAINT uq_gvfin_pit_xml_disclosure UNIQUE (xml_file, disclosure_ref)
);

CREATE INDEX IF NOT EXISTS idx_gvfin_pit_to_date ON gvfin.pit_filings (to_date DESC);
CREATE INDEX IF NOT EXISTS idx_gvfin_pit_reported_date ON gvfin.pit_filings (reported_date DESC);
CREATE INDEX IF NOT EXISTS idx_gvfin_pit_isin ON gvfin.pit_filings (isin);
CREATE INDEX IF NOT EXISTS idx_gvfin_pit_bse_code ON gvfin.pit_filings (bse_code);
CREATE INDEX IF NOT EXISTS idx_gvfin_pit_nse_code ON gvfin.pit_filings (nse_code);
CREATE INDEX IF NOT EXISTS idx_gvfin_pit_app_id ON gvfin.pit_filings (app_id);
CREATE INDEX IF NOT EXISTS idx_gvfin_pit_xml_file ON gvfin.pit_filings (xml_file);

-- Skipped XMLS table
CREATE TABLE IF NOT EXISTS gvfin.pit_skipped_xmls (
    xml_file        TEXT PRIMARY KEY,
    nse_code        VARCHAR(50),
    xml_url         TEXT,
    reason          TEXT NOT NULL,
    is_approved     BOOLEAN NOT NULL DEFAULT FALSE,
    attempts        INTEGER NOT NULL DEFAULT 1,
    first_seen_at   TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_seen_at    TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    reviewed_at     TIMESTAMPTZ
);