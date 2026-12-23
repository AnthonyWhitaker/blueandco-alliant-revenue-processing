-- =============================================================================
-- Alliant Revenue Processing Engine — Database Schema
-- Compatible with SQLite (prototype) and Azure SQL (production)
-- Based on alliant-purchasing-solutions schema patterns
--
-- IMPORTANT: schema_mssql.sql is the T-SQL mirror of this file (engine/db.py
-- picks one or the other based on AZURE_SQL_CONNECTION_STRING). Any table or
-- column added/changed here MUST be mirrored there in the same change.
-- =============================================================================

-- ---------------------------------------------------------------------------
-- SUPPLIER PROFILES
-- One row per supplier (Guerbet, Medline, Conmed, Amerisource, etc.)
-- Defines how to read their file and what Salesforce fields to populate.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS supplier_profile (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    name                    TEXT NOT NULL UNIQUE,          -- "Guerbet"
    description             TEXT,
    contract_id             TEXT,                          -- Salesforce Contract ID
    revenue_type            TEXT NOT NULL DEFAULT 'Admin Fee',
    keep_return_default     TEXT NOT NULL DEFAULT 'Keep',
    -- Column name variations handled via supplier_column_map
    -- Fuzzy matching thresholds (override engine defaults)
    fuzzy_zip_state_threshold   INTEGER NOT NULL DEFAULT 75,
    fuzzy_city_state_threshold  INTEGER NOT NULL DEFAULT 75,
    fuzzy_state_threshold       INTEGER NOT NULL DEFAULT 80,
    fuzzy_nationwide_threshold  INTEGER NOT NULL DEFAULT 85,
    fuzzy_strong_name_threshold INTEGER NOT NULL DEFAULT 95,   -- ZIP/city steps: name that matches although the streets differ
    fuzzy_street_name_threshold INTEGER NOT NULL DEFAULT 60,   -- ZIP/city steps: name enough when street + ZIP are equal
    auto_match_min_confidence   INTEGER NOT NULL DEFAULT 80,   -- member_match: a match below this confidence goes to review
    gpo_id_min_name_score       INTEGER NOT NULL DEFAULT 50,   -- member_match: GPO ID used only if the name scores this (or street + ZIP match)
    -- File reading hints
    header_row              INTEGER NOT NULL DEFAULT 0,    -- 0-based row index for header
    sheet_name              TEXT,                          -- NULL = the tab with the mapped columns
    skip_rows_where_col_null TEXT,                         -- strip summary rows (e.g., "JDE Customer Number")
    max_read_columns        INTEGER,                       -- limit columns read (e.g. 22 for Carolon's wide stray-fill files)
    fee_rate                REAL,                          -- flat rate applied to sales_amount when the file has
                                                            -- no per-row fee column, only a per-row revenue figure
                                                            -- plus a single stated rate (e.g. Labcorp: "3% Admin. Fee due")
    -- Payment ID resolution
    payment_id_source       TEXT NOT NULL DEFAULT 'ledger', -- 'ledger' | 'manual' | 'column'
    payor_filter_name       TEXT,                          -- name to filter ledger on (e.g., "Guerbet")
    -- Job type: which processing pipeline this supplier's files go through.
    --   'row_level'        : one row per facility per period (MemberMatcher) — the default
    --   'pivot_allocation'  : aggregate/pivot workpapers with no facility-level detail —
    --                        extract totals (supplier_extraction_rule) and allocate to
    --                        pre-known facilities (supplier_allocation_rule) instead of matching
    job_type                TEXT NOT NULL DEFAULT 'row_level',
    requires_manual_confirmation INTEGER NOT NULL DEFAULT 0,
    -- Row-level only. 'member_match' (MemberMatcher + Review queue) | 'gpo_key'
    -- (GPO ID verified against gpo_key_entry; unverified rows go to the exceptions report)
    identity_mode           TEXT NOT NULL DEFAULT 'member_match',
    -- 'sum' (Volume = sum of sales_amount) | 'blank' (Volume left empty)
    volume_mode             TEXT NOT NULL DEFAULT 'sum',
    -- 1 = job always lands in needs_review for a human sign-off even if extraction/
    -- allocation succeeded cleanly (default true for pivot_allocation suppliers)
    created_at              TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at              TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- ---------------------------------------------------------------------------
-- SUPPLIER COLUMN MAPPINGS
-- Maps each supplier's raw column names to canonical field names.
-- Canonical fields the engine understands:
--   customer_name, jde_number, process_date, city, state, zip,
--   address, sales_amount, fee_amount, product_line, contract_number
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS supplier_column_map (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    supplier_profile_id     INTEGER NOT NULL REFERENCES supplier_profile(id) ON DELETE CASCADE,
    source_column           TEXT NOT NULL,    -- exact column name in raw file
    canonical_field         TEXT NOT NULL,    -- engine canonical name
    is_required             INTEGER NOT NULL DEFAULT 0,  -- 1=required, 0=optional
    created_at              TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(supplier_profile_id, source_column)
);

-- ---------------------------------------------------------------------------
-- SUPPLIER CATALOG ENTRIES
-- The built-in suppliers (engine/supplier_catalog.py) this database has
-- already been offered. Each is added once, at API startup; recording it here
-- keeps a supplier that was renamed in Admin from coming back under its
-- catalog name.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS supplier_catalog_entry (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    name                    TEXT NOT NULL UNIQUE,   -- supplier name as written in the catalog
    offered_at              TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- ---------------------------------------------------------------------------
-- SUPPLIER EXTRACTION RULES  (Tier C — pivot_allocation job_type)
-- Declares WHERE to find each dollar total in an arbitrarily-shaped pivot /
-- summary workpaper. Generalization of supplier_column_map for suppliers
-- with no facility-level rows to map columns against.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS supplier_extraction_rule (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    supplier_profile_id     INTEGER NOT NULL REFERENCES supplier_profile(id) ON DELETE CASCADE,
    rule_name               TEXT NOT NULL,          -- label for this figure, e.g. "Total Rebate"
    sheet_name              TEXT,                   -- NULL = first sheet
    extraction_method       TEXT NOT NULL,
    -- 'named_cell'      : fixed cell address, e.g. "E8"
    -- 'label_lookup'     : find a cell matching label_text, read the value at a
    --                      fixed (row, col) offset from it
    -- 'label_range_sum'  : find a labeled column/row, sum numeric cells along it
    --                      until a blank or stop_label_text is hit
    -- 'column_sum'       : sum a fixed column (by index or letter) across all data rows
    -- 'header_column_sum': find the column whose header is label_text (anywhere on the sheet) and
    --                      sum the amounts under it; with row_filter_text, only the records that
    --                      contain that text (a record is a row with an amount plus the rows
    --                      below it that have none, e.g. a bank deposit and its description line)
    -- 'formula'          : simple +/-/* arithmetic referencing other rule_names
    --                      already extracted this run (e.g. "Gross - Fees Withheld")
    -- 'manual_entry'     : no automated parsing — a human enters the confirmed
    --                      total on the Upload page (stored in
    --                      revenue_job.manual_totals_json; fallback for pivot
    --                      layouts too irregular for the methods above)
    cell_address            TEXT,                   -- for 'named_cell', e.g. "E8"
    label_text              TEXT,                   -- for 'label_lookup' / 'label_range_sum'
    label_match_mode        TEXT DEFAULT 'exact',    -- 'exact' | 'contains' | 'startswith' | 'fuzzy'
    label_match_threshold   INTEGER DEFAULT 90,      -- used when label_match_mode='fuzzy'
    value_row_offset        INTEGER DEFAULT 1,       -- rows below the matched label cell
    value_col_offset        INTEGER DEFAULT 0,       -- columns right of the matched label cell
    range_axis              TEXT DEFAULT 'column',   -- 'column' (sum downward) | 'row' (sum rightward), for label_range_sum
    column_index            INTEGER,                 -- for 'column_sum' (0-based)
    column_letter           TEXT,                    -- alt spec for 'column_sum', e.g. "F"
    header_row              INTEGER DEFAULT 0,       -- for 'column_sum'
    stop_label_text         TEXT,                    -- optional boundary for 'label_range_sum'
    row_filter_text         TEXT,                    -- optional, for 'header_column_sum': only records containing it
    formula_expression      TEXT,                    -- for 'formula', e.g. "Gross - Fees Withheld"
    is_sales_amount         INTEGER NOT NULL DEFAULT 0, -- 1 = feeds volume instead of fee_amount
    sort_order              INTEGER NOT NULL DEFAULT 0,
    created_at              TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(supplier_profile_id, rule_name)
);

-- ---------------------------------------------------------------------------
-- SUPPLIER ALLOCATION RULES  (Tier C — pivot_allocation job_type)
-- Declares WHO each extracted total belongs to: a fixed single facility, or a
-- fixed split (percent / fixed-amount / remainder) across a small known set.
-- member_id is resolved once at onboarding time against the same member
-- master every other supplier matches against — Tier C never invents a
-- parallel facility concept.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS supplier_allocation_rule (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    supplier_profile_id     INTEGER NOT NULL REFERENCES supplier_profile(id) ON DELETE CASCADE,
    extraction_rule_name    TEXT NOT NULL,          -- which extracted total this allocates
    member_id               INTEGER NOT NULL REFERENCES member(id),
    allocation_type         TEXT NOT NULL DEFAULT 'percent',
    -- 'percent'      : allocation_value is a percentage (0-100) of the total
    -- 'fixed_amount' : allocation_value is a flat dollar amount
    -- 'remainder'    : gets whatever is left after other rows for this
    --                  extraction_rule_name are applied (at most one per rule_name)
    allocation_value        REAL,                   -- NULL for 'remainder'
    contract_number         TEXT,                   -- optional override of supplier_profile.contract_id
    product_line            TEXT,
    is_active               INTEGER NOT NULL DEFAULT 1,
    created_at              TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(supplier_profile_id, extraction_rule_name, member_id)
);

-- ---------------------------------------------------------------------------
-- MEMBER (FACILITY) MASTER
-- Loaded from Account List.xlsx — the central matching target.
-- Equivalent to alliant-purchasing-solutions dbo.company.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS member (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id              TEXT UNIQUE,       -- Salesforce Account ID / Facility ID
    premier_entity_code     TEXT,              -- PEC (preferred)
    alliant_entity_code     TEXT,              -- Fallback if PEC is blank
    entity_code             TEXT,              -- Computed: PEC if set, else Alliant code
    name                    TEXT NOT NULL,     -- Display name from Account List
    canonical_key           TEXT NOT NULL,     -- Normalized/cleaned name for matching
    billing_city            TEXT,
    billing_state           TEXT,
    billing_zip             TEXT,
    billing_street          TEXT,              -- Street, to pick between sites sharing an entity code
    is_primary_site         INTEGER,           -- 1 primary / 0 ship-to site; NULL when the list doesn't say
    -- Pre-normalized fields (stored for fast matching without re-normalizing)
    norm_city               TEXT,
    norm_state              TEXT,
    norm_zip                TEXT,
    is_active               INTEGER NOT NULL DEFAULT 1,
    created_at              TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at              TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS ix_member_canonical_key ON member(canonical_key);
CREATE INDEX IF NOT EXISTS ix_member_entity_code   ON member(entity_code);
CREATE INDEX IF NOT EXISTS ix_member_zip            ON member(norm_zip);
CREATE INDEX IF NOT EXISTS ix_member_state          ON member(norm_state);
-- Covers the member search's change check (core/member_search.py).
CREATE INDEX IF NOT EXISTS ix_member_search_signature ON member(updated_at, is_active);

-- ---------------------------------------------------------------------------
-- MEMBER ALIASES
-- Known alternate names for a member — approved by a user during review.
-- Equivalent to alliant-purchasing-solutions dbo.company_alias.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS member_alias (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    member_id               INTEGER NOT NULL REFERENCES member(id) ON DELETE CASCADE,
    supplier_profile_id     INTEGER REFERENCES supplier_profile(id) ON DELETE SET NULL,
    -- NULL supplier_profile_id = global alias (applies to all suppliers)
    raw_name                TEXT NOT NULL,     -- The alternate name (e.g., "OH MUHLENBERG LLC")
    canonical_key           TEXT NOT NULL,     -- Normalized version
    jde_number              TEXT,              -- If alias is tied to a JDE Customer Number
    approved_by             TEXT,
    approved_at             TIMESTAMP,
    source                  TEXT,              -- where it came from, e.g. the supplier whose review created it ("Medline")
    created_at              TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(supplier_profile_id, canonical_key)
);

CREATE INDEX IF NOT EXISTS ix_member_alias_key ON member_alias(canonical_key);
CREATE INDEX IF NOT EXISTS ix_member_alias_jde ON member_alias(jde_number);

-- ---------------------------------------------------------------------------
-- NON-MEMBERS
-- Supplier accounts a reviewer marked "not a member": member_match sets their
-- rows aside (not_a_member) instead of sending them to review every month.
-- Keyed by JDE number when the row had one, else by the name.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS non_member (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    supplier_profile_id     INTEGER NOT NULL REFERENCES supplier_profile(id) ON DELETE CASCADE,
    jde_number              TEXT,
    raw_name                TEXT,
    source                  TEXT,              -- the supplier's name at the time
    decided_by              TEXT,
    job_id                  INTEGER REFERENCES revenue_job(id) ON DELETE SET NULL,
    created_at              TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS ix_non_member_supplier ON non_member(supplier_profile_id);

-- ---------------------------------------------------------------------------
-- PAYMENT LEDGER
-- Loaded from Ledger.xlsx — maps deposit amounts to Salesforce Payment IDs.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS payment_ledger (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    payor                   TEXT NOT NULL,       -- Supplier name (e.g., "Guerbet")
    payment_received_date   DATE,
    deposit_amount          REAL NOT NULL,
    sf_payment_id           TEXT NOT NULL,       -- Salesforce Payment ID
    contract_id             TEXT,
    notes                   TEXT,
    created_at              TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS ix_ledger_payor        ON payment_ledger(payor COLLATE NOCASE);
CREATE INDEX IF NOT EXISTS ix_ledger_deposit      ON payment_ledger(deposit_amount);

-- ---------------------------------------------------------------------------
-- REVENUE IMPORT JOB
-- One row per file processed. Tracks lifecycle from upload to export.
-- Equivalent to alliant-purchasing-solutions dbo.import_job.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS revenue_job (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    supplier_profile_id     INTEGER NOT NULL REFERENCES supplier_profile(id),
    original_file_name      TEXT NOT NULL,
    file_path               TEXT,              -- Local path or blob path
    status                  TEXT NOT NULL DEFAULT 'uploaded',
    -- Status values: uploaded → validating → validated → processing → needs_review
    --                → completed → failed
    payment_id              TEXT,              -- Resolved Salesforce Payment ID
    payment_id_source       TEXT,              -- 'ledger_auto' | 'manual' | 'column'
    deposit_amount          REAL,              -- Parsed from filename or column
    date_received           DATE,              -- Date file/deposit received
    earned_period_start     DATE,              -- Earliest earned period in file
    earned_period_end       DATE,              -- Latest earned period in file
    contract_id             TEXT,              -- Effective contract ID for this job
    row_count               INTEGER,
    matched_count           INTEGER,
    unmatched_count         INTEGER,
    total_volume            REAL,              -- Sum of sales_amount
    total_revenue           REAL,              -- Sum of fee_amount
    error_message           TEXT,
    error_detail            TEXT,              -- Traceback of a processing failure, for support
    column_mapping_json     TEXT,              -- Confirmed column→canonical mapping
    manual_totals_json      TEXT,              -- Tier C: {rule_name: amount} for manual_entry rules, entered at upload
    timeframe               TEXT,              -- "Pmt For (Time Frame)", entered per run (free text)
    column_fills_json       TEXT,              -- {field: value} written to the blank cells of Upload columns (Export page)
    reconciliation_json     TEXT,              -- Input vs output + exceptions totals (engine/reconciliation.py)
    created_at              TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    completed_at            TIMESTAMP,
    archived_at             TIMESTAMP              -- Set when deleted (soft delete); NULL to restore
);

-- ---------------------------------------------------------------------------
-- REVENUE JOB FILE
-- The source files of a job. One month can arrive as several files; they are
-- combined before processing. revenue_job.file_path keeps the first one.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS revenue_job_file (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id                  INTEGER NOT NULL REFERENCES revenue_job(id) ON DELETE CASCADE,
    original_file_name      TEXT NOT NULL,
    file_path               TEXT NOT NULL,
    sha256                  TEXT NOT NULL,
    row_count               INTEGER,
    sheet_name              TEXT,                          -- tab chosen at upload; NULL = found when read
    column_map_json         TEXT,                          -- {canonical field: header} matched at upload; NULL = column map only
    created_at              TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS ix_job_file_job ON revenue_job_file(job_id);

-- ---------------------------------------------------------------------------
-- GPO KEY ENTRY
-- The supplier's key of correct GPO IDs (identity_mode = 'gpo_key'), loaded
-- from a CSV/XLSX key file (engine/gpo_key.py). Rows are verified by account
-- number, account name and address (street + ZIP); the *_norm columns hold the normalized
-- values compared.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS gpo_key_entry (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    supplier_profile_id     INTEGER NOT NULL REFERENCES supplier_profile(id) ON DELETE CASCADE,
    account_number          TEXT NOT NULL,
    account_name            TEXT,
    address                 TEXT,
    zip                     TEXT,
    gpo_id                  TEXT,
    account_number_norm     TEXT NOT NULL,
    account_name_norm       TEXT,
    address_norm            TEXT,
    zip_norm                TEXT,
    source_file_name        TEXT,
    loaded_at               TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS ix_gpo_key_lookup ON gpo_key_entry(supplier_profile_id, account_number_norm);

-- ---------------------------------------------------------------------------
-- REVENUE ROW
-- One row per line in the raw supplier file.
-- Stores raw values, parsed values, and match results.
-- Equivalent to alliant-purchasing-solutions dbo.import_row.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS revenue_row (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id                  INTEGER NOT NULL REFERENCES revenue_job(id) ON DELETE CASCADE,
    row_number              INTEGER NOT NULL,
    raw_row_json            TEXT,              -- Full original row as JSON
    -- Parsed canonical fields
    jde_number              TEXT,
    customer_name           TEXT,
    process_date            DATE,
    city                    TEXT,
    state                   TEXT,
    zip                     TEXT,
    address                 TEXT,
    sales_amount            REAL,
    fee_amount              REAL,
    product_line            TEXT,
    contract_number         TEXT,
    -- Member matching results
    matched_member_id       INTEGER REFERENCES member(id),
    match_method            TEXT,   -- 'jde_history'|'zip_state'|'city_state'|'state'|'nationwide'|'alias'|'unmatched'
    match_score             INTEGER,
    match_geo_filter        TEXT,   -- Which geographic filter was active during match
    entity_code             TEXT,   -- PEC or Alliant code from matched member
    account_id              TEXT,   -- Salesforce Account ID from matched member
    account_name_db         TEXT,   -- Canonical name from Account List
    -- Processing status
    match_status            TEXT NOT NULL DEFAULT 'pending',
    -- Values: pending | matched | unmatched | needs_review | alias_matched
    validation_status       TEXT NOT NULL DEFAULT 'pending',
    -- Values: pending | valid | invalid
    -- Where the row came from (a job can combine several files)
    source_file             TEXT,
    source_row              INTEGER,           -- 1-based spreadsheet row
    file_entity_code        TEXT,              -- GPO ID / entity code as written in the file
    exception_reason        TEXT,              -- gpo_key mode: why the row didn't verify
    duplicate_group         INTEGER,           -- rows with identical content share a group number
    created_at              TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS ix_rev_row_job        ON revenue_row(job_id);
CREATE INDEX IF NOT EXISTS ix_rev_row_job_row    ON revenue_row(job_id, row_number);
CREATE INDEX IF NOT EXISTS ix_rev_row_jde        ON revenue_row(jde_number);
CREATE INDEX IF NOT EXISTS ix_rev_row_status     ON revenue_row(match_status);
CREATE INDEX IF NOT EXISTS ix_rev_row_member     ON revenue_row(matched_member_id);

-- ---------------------------------------------------------------------------
-- MEMBER REVIEW ITEM
-- Rows that couldn't be auto-matched — presented to user for decision.
-- Equivalent to alliant-purchasing-solutions dbo.review_item.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS member_review_item (
    id                          INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id                      INTEGER NOT NULL REFERENCES revenue_job(id) ON DELETE CASCADE,
    -- The unmatched customer info (grouped by JDE number or name if no JDE)
    jde_number                  TEXT,
    customer_name_sample        TEXT,   -- Representative raw name
    canonical_key               TEXT,   -- Normalized version
    city                        TEXT,
    state                       TEXT,
    zip                         TEXT,
    -- Best suggestion from fuzzy engine
    suggested_member_id         INTEGER REFERENCES member(id),
    suggested_match_score       INTEGER,
    review_reason               TEXT,   -- why it's here when not just unmatched: gpo_id_conflict | jde_gpo_conflict | entity_code_no_primary | fuzzy_suggestion | low_confidence | gpo_key_fallback
    key_reason                  TEXT,   -- gpo_key_then_member: why the row failed the GPO key (KEY_* reason)
    candidates_json             TEXT,   -- [{member_id, score, via}] members to show the reviewer
    -- Impact metrics
    total_fee                   REAL,
    total_sales                 REAL,
    affected_row_count          INTEGER,
    -- Review outcome
    status                      TEXT NOT NULL DEFAULT 'pending',
    -- Values: pending | approved | dismissed | skipped
    resolved_member_id          INTEGER REFERENCES member(id),
    resolution_scope            TEXT,   -- 'job_only' | 'supplier' | 'global'
    resolved_by                 TEXT,
    resolved_at                 TIMESTAMP,
    notes                       TEXT,
    created_at                  TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS ix_review_job    ON member_review_item(job_id);
CREATE INDEX IF NOT EXISTS ix_review_status ON member_review_item(status);

-- ---------------------------------------------------------------------------
-- REVENUE OUTPUT ROW
-- One row per (PEC × earned_period) aggregated result — the upload tab.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS revenue_output_row (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id                  INTEGER NOT NULL REFERENCES revenue_job(id) ON DELETE CASCADE,
    pec                     TEXT NOT NULL,       -- Entity Code
    facility_id             TEXT,                -- Salesforce Account ID
    contract_id             TEXT,
    payment_id              TEXT,
    volume                  REAL,                -- Sum of sales_amount
    total_revenue           REAL,                -- Sum of fee_amount
    revenue_type            TEXT NOT NULL DEFAULT 'Admin Fee',
    keep_return             TEXT NOT NULL DEFAULT 'Keep',
    earned_period           DATE,                -- First of month
    quarter_label           TEXT,                -- e.g., "3Q2025"
    date_received           DATE,
    comments                TEXT,
    date_refunded           DATE,
    rebate_retained         TEXT,
    amount_retained         REAL,
    retained_reason         TEXT,
    created_at              TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS ix_output_job ON revenue_output_row(job_id);
CREATE INDEX IF NOT EXISTS ix_output_pec ON revenue_output_row(pec);

-- ---------------------------------------------------------------------------
-- EXCEPTION
-- Processing errors and warnings, tied to job and optionally to a row.
-- Equivalent to alliant-purchasing-solutions dbo.exception.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS exception (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id                  INTEGER NOT NULL REFERENCES revenue_job(id) ON DELETE CASCADE,
    row_id                  INTEGER REFERENCES revenue_row(id) ON DELETE SET NULL,
    exception_type          TEXT NOT NULL,
    -- Types: missing_required_column | unmatched_customer | ambiguous_match
    --        | payment_id_not_found | revenue_reconciliation_mismatch
    --        | date_parse_error | processing_error | missing_entity_code
    message                 TEXT NOT NULL,
    severity                TEXT NOT NULL DEFAULT 'warning',
    -- Values: info | warning | error
    status                  TEXT NOT NULL DEFAULT 'open',
    -- Values: open | resolved | acknowledged
    created_at              TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS ix_exc_job      ON exception(job_id);
CREATE INDEX IF NOT EXISTS ix_exc_type     ON exception(exception_type);
CREATE INDEX IF NOT EXISTS ix_exc_severity ON exception(severity);

-- ---------------------------------------------------------------------------
-- EXPORT FILE
-- References to generated output files (Upload XLSX, Exception reports, etc.)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS export_file (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id                  INTEGER NOT NULL REFERENCES revenue_job(id) ON DELETE CASCADE,
    artifact_type           TEXT NOT NULL,
    -- Types: salesforce_upload | validation_report | exception_report | jde_mapping
    file_name               TEXT NOT NULL,
    file_path               TEXT,
    created_at              TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- ---------------------------------------------------------------------------
-- JDE MAPPING (cross-job history for faster re-matching)
-- Tracks JDE Customer Number → member_id mappings learned across jobs.
-- Equivalent to the "previous mapping" pattern in guerbet_processor.py
-- but stored persistently in the DB instead of re-read from processed files.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS jde_member_history (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    supplier_profile_id     INTEGER NOT NULL REFERENCES supplier_profile(id) ON DELETE CASCADE,
    jde_number              TEXT NOT NULL,
    member_id               INTEGER NOT NULL REFERENCES member(id),
    first_seen_job_id       INTEGER REFERENCES revenue_job(id),
    last_seen_job_id        INTEGER REFERENCES revenue_job(id),
    occurrence_count        INTEGER NOT NULL DEFAULT 1,
    created_at              TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at              TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(supplier_profile_id, jde_number)
);

CREATE INDEX IF NOT EXISTS ix_jde_history_supplier ON jde_member_history(supplier_profile_id);
CREATE INDEX IF NOT EXISTS ix_jde_history_jde      ON jde_member_history(jde_number);

-- ---------------------------------------------------------------------------
-- SCHEMA METADATA
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS schema_version (
    version     INTEGER PRIMARY KEY,
    applied_at  TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    description TEXT
);

INSERT OR IGNORE INTO schema_version(version, description)
VALUES (1, 'Initial revenue processing engine schema');
