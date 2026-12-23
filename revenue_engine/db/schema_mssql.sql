-- =============================================================================
-- Alliant Revenue Processing Engine — Database Schema (Azure SQL / T-SQL)
-- Converted from SQLite schema.sql
--
-- IMPORTANT: this file must stay in sync with schema.sql (engine/db.py picks
-- one or the other based on AZURE_SQL_CONNECTION_STRING). Any table or
-- column added/changed in schema.sql MUST be mirrored here in the same change.
-- =============================================================================

-- ---------------------------------------------------------------------------
-- SUPPLIER PROFILES
-- ---------------------------------------------------------------------------
IF NOT EXISTS (SELECT * FROM sys.tables WHERE name = 'supplier_profile')
BEGIN
    CREATE TABLE supplier_profile (
        id                          INT IDENTITY(1,1) PRIMARY KEY,
        name                        NVARCHAR(500) NOT NULL UNIQUE,
        description                 NVARCHAR(MAX),
        contract_id                 NVARCHAR(500),
        revenue_type                NVARCHAR(500) NOT NULL DEFAULT 'Admin Fee',
        keep_return_default         NVARCHAR(500) NOT NULL DEFAULT 'Keep',
        fuzzy_zip_state_threshold   INT NOT NULL DEFAULT 75,
        fuzzy_city_state_threshold  INT NOT NULL DEFAULT 75,
        fuzzy_state_threshold       INT NOT NULL DEFAULT 80,
        fuzzy_nationwide_threshold  INT NOT NULL DEFAULT 85,
        fuzzy_strong_name_threshold INT NOT NULL DEFAULT 95,
        fuzzy_street_name_threshold INT NOT NULL DEFAULT 60,
        auto_match_min_confidence   INT NOT NULL DEFAULT 80,
        gpo_id_min_name_score       INT NOT NULL DEFAULT 50,
        header_row                  INT NOT NULL DEFAULT 0,
        sheet_name                  NVARCHAR(500),
        skip_rows_where_col_null    NVARCHAR(500),
        max_read_columns            INT,
        fee_rate                    FLOAT,
        payment_id_source           NVARCHAR(500) NOT NULL DEFAULT 'ledger',
        payor_filter_name           NVARCHAR(500),
        -- Job type: which processing pipeline this supplier's files go through.
        --   'row_level'        : one row per facility per period (MemberMatcher) — the default
        --   'pivot_allocation' : aggregate/pivot workpapers with no facility-level detail —
        --                        extract totals (supplier_extraction_rule) and allocate to
        --                        pre-known facilities (supplier_allocation_rule) instead of matching
        job_type                    NVARCHAR(50) NOT NULL DEFAULT 'row_level',
        requires_manual_confirmation INT NOT NULL DEFAULT 0,
        identity_mode               NVARCHAR(50) NOT NULL DEFAULT 'member_match',
        volume_mode                 NVARCHAR(50) NOT NULL DEFAULT 'sum',
        created_at                  DATETIME2 NOT NULL DEFAULT GETUTCDATE(),
        updated_at                  DATETIME2 NOT NULL DEFAULT GETUTCDATE()
    );
END
GO

-- ---------------------------------------------------------------------------
-- SUPPLIER COLUMN MAPPINGS
-- ---------------------------------------------------------------------------
IF NOT EXISTS (SELECT * FROM sys.tables WHERE name = 'supplier_column_map')
BEGIN
    CREATE TABLE supplier_column_map (
        id                      INT IDENTITY(1,1) PRIMARY KEY,
        supplier_profile_id     INT NOT NULL REFERENCES supplier_profile(id) ON DELETE CASCADE,
        source_column           NVARCHAR(500) NOT NULL,
        canonical_field         NVARCHAR(500) NOT NULL,
        is_required             INT NOT NULL DEFAULT 0,
        created_at              DATETIME2 NOT NULL DEFAULT GETUTCDATE(),
        UNIQUE(supplier_profile_id, source_column)
    );
END
GO

-- ---------------------------------------------------------------------------
-- MEMBER (FACILITY) MASTER
-- ---------------------------------------------------------------------------
IF NOT EXISTS (SELECT * FROM sys.tables WHERE name = 'member')
BEGIN
    CREATE TABLE member (
        id                      INT IDENTITY(1,1) PRIMARY KEY,
        account_id              NVARCHAR(500),     -- unique when set: ux_member_account_id below
        premier_entity_code     NVARCHAR(500),
        alliant_entity_code     NVARCHAR(500),
        entity_code             NVARCHAR(500),
        name                    NVARCHAR(MAX) NOT NULL,
        canonical_key           NVARCHAR(500) NOT NULL,
        billing_city            NVARCHAR(500),
        billing_state           NVARCHAR(500),
        billing_zip             NVARCHAR(500),
        billing_street          NVARCHAR(500),
        is_primary_site         INT,
        norm_city               NVARCHAR(500),
        norm_state              NVARCHAR(500),
        norm_zip                NVARCHAR(500),
        is_active               INT NOT NULL DEFAULT 1,
        created_at              DATETIME2 NOT NULL DEFAULT GETUTCDATE(),
        updated_at              DATETIME2 NOT NULL DEFAULT GETUTCDATE()
    );
END
GO

-- account_id is unique when set; any number of members may have none (added by hand during
-- Review, or from an Account List row without an ID). A plain UNIQUE column allows only one
-- NULL on SQL Server, so databases created with one have that constraint replaced here.
DECLARE @uq sysname = (
    SELECT TOP 1 kc.name
    FROM sys.key_constraints kc
    JOIN sys.index_columns ic ON ic.object_id = kc.parent_object_id AND ic.index_id = kc.unique_index_id
    JOIN sys.columns c ON c.object_id = ic.object_id AND c.column_id = ic.column_id
    WHERE kc.parent_object_id = OBJECT_ID('member') AND kc.type = 'UQ' AND c.name = 'account_id'
);
IF @uq IS NOT NULL
BEGIN
    DECLARE @drop NVARCHAR(400) = N'ALTER TABLE member DROP CONSTRAINT ' + QUOTENAME(@uq);
    EXEC sp_executesql @drop;
END
IF NOT EXISTS (SELECT * FROM sys.indexes WHERE name = 'ux_member_account_id')
    CREATE UNIQUE INDEX ux_member_account_id ON member(account_id) WHERE account_id IS NOT NULL;
GO

IF NOT EXISTS (SELECT * FROM sys.indexes WHERE name = 'ix_member_canonical_key')
    CREATE INDEX ix_member_canonical_key ON member(canonical_key);
GO

IF NOT EXISTS (SELECT * FROM sys.indexes WHERE name = 'ix_member_entity_code')
    CREATE INDEX ix_member_entity_code ON member(entity_code);
GO

IF NOT EXISTS (SELECT * FROM sys.indexes WHERE name = 'ix_member_zip')
    CREATE INDEX ix_member_zip ON member(norm_zip);
GO

IF NOT EXISTS (SELECT * FROM sys.indexes WHERE name = 'ix_member_state')
    CREATE INDEX ix_member_state ON member(norm_state);
GO

-- Covers the member search's change check (count, active count, latest updated_at: core/member_search.py),
-- so it reads this small index instead of the whole table.
IF NOT EXISTS (SELECT * FROM sys.indexes WHERE name = 'ix_member_search_signature')
    CREATE INDEX ix_member_search_signature ON member(updated_at, is_active);
GO

-- ---------------------------------------------------------------------------
-- SUPPLIER CATALOG ENTRIES
-- The built-in suppliers (engine/supplier_catalog.py) this database has
-- already been offered — see schema.sql.
-- ---------------------------------------------------------------------------
IF NOT EXISTS (SELECT * FROM sys.tables WHERE name = 'supplier_catalog_entry')
BEGIN
    CREATE TABLE supplier_catalog_entry (
        id                      INT IDENTITY(1,1) PRIMARY KEY,
        name                    NVARCHAR(500) NOT NULL UNIQUE,
        offered_at              DATETIME2 NOT NULL DEFAULT GETUTCDATE()
    );
END
GO

-- ---------------------------------------------------------------------------
-- SUPPLIER EXTRACTION RULES  (Tier C — pivot_allocation job_type)
-- Declares WHERE to find each dollar total in an arbitrarily-shaped pivot /
-- summary workpaper. Generalization of supplier_column_map for suppliers
-- with no facility-level rows to map columns against.
-- ---------------------------------------------------------------------------
IF NOT EXISTS (SELECT * FROM sys.tables WHERE name = 'supplier_extraction_rule')
BEGIN
    CREATE TABLE supplier_extraction_rule (
        id                      INT IDENTITY(1,1) PRIMARY KEY,
        supplier_profile_id     INT NOT NULL REFERENCES supplier_profile(id) ON DELETE CASCADE,
        rule_name               NVARCHAR(500) NOT NULL,
        sheet_name              NVARCHAR(500),
        extraction_method       NVARCHAR(50) NOT NULL,
        -- 'named_cell' | 'label_lookup' | 'label_range_sum' | 'column_sum' |
        -- 'header_column_sum' | 'formula' | 'manual_entry' — see schema.sql for full method docs
        cell_address            NVARCHAR(50),
        label_text              NVARCHAR(500),
        label_match_mode        NVARCHAR(50) DEFAULT 'exact',
        label_match_threshold   INT DEFAULT 90,
        value_row_offset        INT DEFAULT 1,
        value_col_offset        INT DEFAULT 0,
        range_axis              NVARCHAR(50) DEFAULT 'column',
        column_index            INT,
        column_letter           NVARCHAR(10),
        header_row              INT DEFAULT 0,
        stop_label_text         NVARCHAR(500),
        row_filter_text         NVARCHAR(500),
        formula_expression      NVARCHAR(MAX),
        is_sales_amount         INT NOT NULL DEFAULT 0,
        sort_order              INT NOT NULL DEFAULT 0,
        created_at              DATETIME2 NOT NULL DEFAULT GETUTCDATE(),
        UNIQUE(supplier_profile_id, rule_name)
    );
END
GO

-- ---------------------------------------------------------------------------
-- SUPPLIER ALLOCATION RULES  (Tier C — pivot_allocation job_type)
-- Declares WHO each extracted total belongs to. member_id resolves against
-- the same member master every other supplier matches against.
-- ---------------------------------------------------------------------------
IF NOT EXISTS (SELECT * FROM sys.tables WHERE name = 'supplier_allocation_rule')
BEGIN
    CREATE TABLE supplier_allocation_rule (
        id                      INT IDENTITY(1,1) PRIMARY KEY,
        supplier_profile_id     INT NOT NULL REFERENCES supplier_profile(id) ON DELETE CASCADE,
        extraction_rule_name    NVARCHAR(500) NOT NULL,
        member_id               INT NOT NULL REFERENCES member(id),
        allocation_type         NVARCHAR(50) NOT NULL DEFAULT 'percent',
        -- 'percent' | 'fixed_amount' | 'remainder' — see schema.sql for full docs
        allocation_value        FLOAT,
        contract_number         NVARCHAR(500),
        product_line            NVARCHAR(500),
        is_active               INT NOT NULL DEFAULT 1,
        created_at              DATETIME2 NOT NULL DEFAULT GETUTCDATE(),
        UNIQUE(supplier_profile_id, extraction_rule_name, member_id)
    );
END
GO

-- ---------------------------------------------------------------------------
-- MEMBER ALIASES
-- ---------------------------------------------------------------------------
IF NOT EXISTS (SELECT * FROM sys.tables WHERE name = 'member_alias')
BEGIN
    CREATE TABLE member_alias (
        id                      INT IDENTITY(1,1) PRIMARY KEY,
        member_id               INT NOT NULL REFERENCES member(id) ON DELETE CASCADE,
        supplier_profile_id     INT REFERENCES supplier_profile(id) ON DELETE SET NULL,
        raw_name                NVARCHAR(MAX) NOT NULL,
        canonical_key           NVARCHAR(500) NOT NULL,
        jde_number              NVARCHAR(500),
        approved_by             NVARCHAR(500),
        approved_at             DATETIME2,
        source                  NVARCHAR(500),
        created_at              DATETIME2 NOT NULL DEFAULT GETUTCDATE(),
        UNIQUE(supplier_profile_id, canonical_key)
    );
END
GO

IF NOT EXISTS (SELECT * FROM sys.tables WHERE name = 'non_member')
BEGIN
    CREATE TABLE non_member (
        id                      INT IDENTITY(1,1) PRIMARY KEY,
        supplier_profile_id     INT NOT NULL REFERENCES supplier_profile(id) ON DELETE CASCADE,
        jde_number              NVARCHAR(500),
        raw_name                NVARCHAR(MAX),
        source                  NVARCHAR(500),
        decided_by              NVARCHAR(500),
        job_id                  INT,              -- the job where the decision was made (no FK: revenue_job is created later)
        created_at              DATETIME2 NOT NULL DEFAULT GETUTCDATE()
    );
END
GO

IF NOT EXISTS (SELECT * FROM sys.indexes WHERE name = 'ix_non_member_supplier')
    CREATE INDEX ix_non_member_supplier ON non_member(supplier_profile_id);
GO

IF NOT EXISTS (SELECT * FROM sys.indexes WHERE name = 'ix_member_alias_key')
    CREATE INDEX ix_member_alias_key ON member_alias(canonical_key);
GO

IF NOT EXISTS (SELECT * FROM sys.indexes WHERE name = 'ix_member_alias_jde')
    CREATE INDEX ix_member_alias_jde ON member_alias(jde_number);
GO

-- ---------------------------------------------------------------------------
-- PAYMENT LEDGER
-- ---------------------------------------------------------------------------
IF NOT EXISTS (SELECT * FROM sys.tables WHERE name = 'payment_ledger')
BEGIN
    CREATE TABLE payment_ledger (
        id                      INT IDENTITY(1,1) PRIMARY KEY,
        payor                   NVARCHAR(500) NOT NULL,
        payment_received_date   DATE,
        deposit_amount          FLOAT NOT NULL,
        sf_payment_id           NVARCHAR(500) NOT NULL,
        contract_id             NVARCHAR(500),
        notes                   NVARCHAR(MAX),
        created_at              DATETIME2 NOT NULL DEFAULT GETUTCDATE()
    );
END
GO

IF NOT EXISTS (SELECT * FROM sys.indexes WHERE name = 'ix_ledger_payor')
    CREATE INDEX ix_ledger_payor ON payment_ledger(payor);
GO

IF NOT EXISTS (SELECT * FROM sys.indexes WHERE name = 'ix_ledger_deposit')
    CREATE INDEX ix_ledger_deposit ON payment_ledger(deposit_amount);
GO

-- ---------------------------------------------------------------------------
-- REVENUE IMPORT JOB
-- ---------------------------------------------------------------------------
IF NOT EXISTS (SELECT * FROM sys.tables WHERE name = 'revenue_job')
BEGIN
    CREATE TABLE revenue_job (
        id                      INT IDENTITY(1,1) PRIMARY KEY,
        supplier_profile_id     INT NOT NULL REFERENCES supplier_profile(id),
        original_file_name      NVARCHAR(MAX) NOT NULL,
        file_path               NVARCHAR(MAX),
        status                  NVARCHAR(500) NOT NULL DEFAULT 'uploaded',
        payment_id              NVARCHAR(500),
        payment_id_source       NVARCHAR(500),
        deposit_amount          FLOAT,
        date_received           DATE,
        earned_period_start     DATE,
        earned_period_end       DATE,
        contract_id             NVARCHAR(500),
        row_count               INT,
        matched_count           INT,
        unmatched_count         INT,
        total_volume            FLOAT,
        total_revenue           FLOAT,
        error_message           NVARCHAR(MAX),
        error_detail            NVARCHAR(MAX),
        column_mapping_json     NVARCHAR(MAX),
        manual_totals_json      NVARCHAR(MAX),  -- Tier C: {rule_name: amount} for manual_entry rules
        timeframe               NVARCHAR(500),
        column_fills_json       NVARCHAR(MAX),
        reconciliation_json     NVARCHAR(MAX),
        created_at              DATETIME2 NOT NULL DEFAULT GETUTCDATE(),
        completed_at            DATETIME2,
        archived_at             DATETIME2
    );
END
GO

-- ---------------------------------------------------------------------------
-- REVENUE JOB FILE (source files of a job; see schema.sql)
-- ---------------------------------------------------------------------------
IF NOT EXISTS (SELECT * FROM sys.tables WHERE name = 'revenue_job_file')
BEGIN
    CREATE TABLE revenue_job_file (
        id                      INT IDENTITY(1,1) PRIMARY KEY,
        job_id                  INT NOT NULL REFERENCES revenue_job(id) ON DELETE CASCADE,
        original_file_name      NVARCHAR(MAX) NOT NULL,
        file_path               NVARCHAR(MAX) NOT NULL,
        sha256                  NVARCHAR(64) NOT NULL,
        row_count               INT,
        sheet_name              NVARCHAR(500),
        column_map_json         NVARCHAR(MAX),
        created_at              DATETIME2 NOT NULL DEFAULT GETUTCDATE()
    );
END
GO

IF NOT EXISTS (SELECT * FROM sys.indexes WHERE name = 'ix_job_file_job')
    CREATE INDEX ix_job_file_job ON revenue_job_file(job_id);
GO

-- ---------------------------------------------------------------------------
-- GPO KEY ENTRY (supplier key of correct GPO IDs; see schema.sql)
-- ---------------------------------------------------------------------------
IF NOT EXISTS (SELECT * FROM sys.tables WHERE name = 'gpo_key_entry')
BEGIN
    CREATE TABLE gpo_key_entry (
        id                      INT IDENTITY(1,1) PRIMARY KEY,
        supplier_profile_id     INT NOT NULL REFERENCES supplier_profile(id) ON DELETE CASCADE,
        account_number          NVARCHAR(500) NOT NULL,
        account_name            NVARCHAR(MAX),
        address                 NVARCHAR(MAX),
        zip                     NVARCHAR(50),
        gpo_id                  NVARCHAR(500),
        account_number_norm     NVARCHAR(500) NOT NULL,
        account_name_norm       NVARCHAR(MAX),
        address_norm            NVARCHAR(MAX),
        zip_norm                NVARCHAR(50),
        source_file_name        NVARCHAR(MAX),
        loaded_at               DATETIME2 NOT NULL DEFAULT GETUTCDATE()
    );
END
GO

IF NOT EXISTS (SELECT * FROM sys.indexes WHERE name = 'ix_gpo_key_lookup')
    CREATE INDEX ix_gpo_key_lookup ON gpo_key_entry(supplier_profile_id, account_number_norm);
GO

-- ---------------------------------------------------------------------------
-- REVENUE ROW
-- ---------------------------------------------------------------------------
IF NOT EXISTS (SELECT * FROM sys.tables WHERE name = 'revenue_row')
BEGIN
    CREATE TABLE revenue_row (
        id                      INT IDENTITY(1,1) PRIMARY KEY,
        job_id                  INT NOT NULL REFERENCES revenue_job(id) ON DELETE CASCADE,
        row_number              INT NOT NULL,
        raw_row_json            NVARCHAR(MAX),
        jde_number              NVARCHAR(500),
        customer_name           NVARCHAR(MAX),
        process_date            DATE,
        city                    NVARCHAR(500),
        state                   NVARCHAR(500),
        zip                     NVARCHAR(500),
        address                 NVARCHAR(MAX),
        sales_amount            FLOAT,
        fee_amount              FLOAT,
        product_line            NVARCHAR(500),
        contract_number         NVARCHAR(500),
        matched_member_id       INT REFERENCES member(id),
        match_method            NVARCHAR(500),
        match_score             INT,
        match_geo_filter        NVARCHAR(500),
        entity_code             NVARCHAR(500),
        account_id              NVARCHAR(500),
        account_name_db         NVARCHAR(MAX),
        match_status            NVARCHAR(500) NOT NULL DEFAULT 'pending',
        validation_status       NVARCHAR(500) NOT NULL DEFAULT 'pending',
        source_file             NVARCHAR(MAX),
        source_row              INT,
        file_entity_code        NVARCHAR(500),
        exception_reason        NVARCHAR(500),
        duplicate_group         INT,
        created_at              DATETIME2 NOT NULL DEFAULT GETUTCDATE()
    );
END
GO

IF NOT EXISTS (SELECT * FROM sys.indexes WHERE name = 'ix_rev_row_job')
    CREATE INDEX ix_rev_row_job ON revenue_row(job_id);
GO

-- Setting duplicate_group on the duplicate rows once every file is read (engine/processor.py).
IF NOT EXISTS (SELECT * FROM sys.indexes WHERE name = 'ix_rev_row_job_row')
    CREATE INDEX ix_rev_row_job_row ON revenue_row(job_id, row_number);
GO

IF NOT EXISTS (SELECT * FROM sys.indexes WHERE name = 'ix_rev_row_jde')
    CREATE INDEX ix_rev_row_jde ON revenue_row(jde_number);
GO

IF NOT EXISTS (SELECT * FROM sys.indexes WHERE name = 'ix_rev_row_status')
    CREATE INDEX ix_rev_row_status ON revenue_row(match_status);
GO

IF NOT EXISTS (SELECT * FROM sys.indexes WHERE name = 'ix_rev_row_member')
    CREATE INDEX ix_rev_row_member ON revenue_row(matched_member_id);
GO

-- ---------------------------------------------------------------------------
-- MEMBER REVIEW ITEM
-- ---------------------------------------------------------------------------
IF NOT EXISTS (SELECT * FROM sys.tables WHERE name = 'member_review_item')
BEGIN
    CREATE TABLE member_review_item (
        id                          INT IDENTITY(1,1) PRIMARY KEY,
        job_id                      INT NOT NULL REFERENCES revenue_job(id) ON DELETE CASCADE,
        jde_number                  NVARCHAR(500),
        customer_name_sample        NVARCHAR(MAX),
        canonical_key               NVARCHAR(500),
        city                        NVARCHAR(500),
        state                       NVARCHAR(500),
        zip                         NVARCHAR(500),
        suggested_member_id         INT REFERENCES member(id),
        suggested_match_score       INT,
        review_reason               NVARCHAR(500),
        key_reason                  NVARCHAR(500),
        candidates_json             NVARCHAR(MAX),
        total_fee                   FLOAT,
        total_sales                 FLOAT,
        affected_row_count          INT,
        status                      NVARCHAR(500) NOT NULL DEFAULT 'pending',
        resolved_member_id          INT REFERENCES member(id),
        resolution_scope            NVARCHAR(500),
        resolved_by                 NVARCHAR(500),
        resolved_at                 DATETIME2,
        notes                       NVARCHAR(MAX),
        created_at                  DATETIME2 NOT NULL DEFAULT GETUTCDATE()
    );
END
GO

IF NOT EXISTS (SELECT * FROM sys.indexes WHERE name = 'ix_review_job')
    CREATE INDEX ix_review_job ON member_review_item(job_id);
GO

IF NOT EXISTS (SELECT * FROM sys.indexes WHERE name = 'ix_review_status')
    CREATE INDEX ix_review_status ON member_review_item(status);
GO

-- ---------------------------------------------------------------------------
-- REVENUE OUTPUT ROW
-- ---------------------------------------------------------------------------
IF NOT EXISTS (SELECT * FROM sys.tables WHERE name = 'revenue_output_row')
BEGIN
    CREATE TABLE revenue_output_row (
        id                      INT IDENTITY(1,1) PRIMARY KEY,
        job_id                  INT NOT NULL REFERENCES revenue_job(id) ON DELETE CASCADE,
        pec                     NVARCHAR(500) NOT NULL,
        facility_id             NVARCHAR(500),
        contract_id             NVARCHAR(500),
        payment_id              NVARCHAR(500),
        volume                  FLOAT,
        total_revenue           FLOAT,
        revenue_type            NVARCHAR(500) NOT NULL DEFAULT 'Admin Fee',
        keep_return             NVARCHAR(500) NOT NULL DEFAULT 'Keep',
        earned_period           DATE,
        quarter_label           NVARCHAR(500),
        date_received           DATE,
        comments                NVARCHAR(MAX),
        date_refunded           DATE,
        rebate_retained         NVARCHAR(500),
        amount_retained         FLOAT,
        retained_reason         NVARCHAR(MAX),
        created_at              DATETIME2 NOT NULL DEFAULT GETUTCDATE()
    );
END
GO

IF NOT EXISTS (SELECT * FROM sys.indexes WHERE name = 'ix_output_job')
    CREATE INDEX ix_output_job ON revenue_output_row(job_id);
GO

IF NOT EXISTS (SELECT * FROM sys.indexes WHERE name = 'ix_output_pec')
    CREATE INDEX ix_output_pec ON revenue_output_row(pec);
GO

-- ---------------------------------------------------------------------------
-- EXCEPTION
-- ---------------------------------------------------------------------------
IF NOT EXISTS (SELECT * FROM sys.tables WHERE name = 'exception')
BEGIN
    CREATE TABLE exception (
        id                      INT IDENTITY(1,1) PRIMARY KEY,
        job_id                  INT NOT NULL REFERENCES revenue_job(id) ON DELETE CASCADE,
        row_id                  INT REFERENCES revenue_row(id),
        exception_type          NVARCHAR(500) NOT NULL,
        message                 NVARCHAR(MAX) NOT NULL,
        severity                NVARCHAR(500) NOT NULL DEFAULT 'warning',
        status                  NVARCHAR(500) NOT NULL DEFAULT 'open',
        created_at              DATETIME2 NOT NULL DEFAULT GETUTCDATE()
    );
END
GO

IF NOT EXISTS (SELECT * FROM sys.indexes WHERE name = 'ix_exc_job')
    CREATE INDEX ix_exc_job ON exception(job_id);
GO

IF NOT EXISTS (SELECT * FROM sys.indexes WHERE name = 'ix_exc_type')
    CREATE INDEX ix_exc_type ON exception(exception_type);
GO

IF NOT EXISTS (SELECT * FROM sys.indexes WHERE name = 'ix_exc_severity')
    CREATE INDEX ix_exc_severity ON exception(severity);
GO

-- ---------------------------------------------------------------------------
-- EXPORT FILE
-- ---------------------------------------------------------------------------
IF NOT EXISTS (SELECT * FROM sys.tables WHERE name = 'export_file')
BEGIN
    CREATE TABLE export_file (
        id                      INT IDENTITY(1,1) PRIMARY KEY,
        job_id                  INT NOT NULL REFERENCES revenue_job(id) ON DELETE CASCADE,
        artifact_type           NVARCHAR(500) NOT NULL,
        file_name               NVARCHAR(MAX) NOT NULL,
        file_path               NVARCHAR(MAX),
        created_at              DATETIME2 NOT NULL DEFAULT GETUTCDATE()
    );
END
GO

-- ---------------------------------------------------------------------------
-- JDE MAPPING (cross-job history)
-- ---------------------------------------------------------------------------
IF NOT EXISTS (SELECT * FROM sys.tables WHERE name = 'jde_member_history')
BEGIN
    CREATE TABLE jde_member_history (
        id                      INT IDENTITY(1,1) PRIMARY KEY,
        supplier_profile_id     INT NOT NULL REFERENCES supplier_profile(id) ON DELETE CASCADE,
        jde_number              NVARCHAR(500) NOT NULL,
        member_id               INT NOT NULL REFERENCES member(id),
        first_seen_job_id       INT REFERENCES revenue_job(id),
        last_seen_job_id        INT REFERENCES revenue_job(id),
        occurrence_count        INT NOT NULL DEFAULT 1,
        created_at              DATETIME2 NOT NULL DEFAULT GETUTCDATE(),
        updated_at              DATETIME2 NOT NULL DEFAULT GETUTCDATE(),
        UNIQUE(supplier_profile_id, jde_number)
    );
END
GO

IF NOT EXISTS (SELECT * FROM sys.indexes WHERE name = 'ix_jde_history_supplier')
    CREATE INDEX ix_jde_history_supplier ON jde_member_history(supplier_profile_id);
GO

IF NOT EXISTS (SELECT * FROM sys.indexes WHERE name = 'ix_jde_history_jde')
    CREATE INDEX ix_jde_history_jde ON jde_member_history(jde_number);
GO

-- ---------------------------------------------------------------------------
-- SCHEMA METADATA
-- ---------------------------------------------------------------------------
IF NOT EXISTS (SELECT * FROM sys.tables WHERE name = 'schema_version')
BEGIN
    CREATE TABLE schema_version (
        version         INT PRIMARY KEY,
        applied_at      DATETIME2 NOT NULL DEFAULT GETUTCDATE(),
        description     NVARCHAR(MAX)
    );
END
GO

IF NOT EXISTS (SELECT * FROM schema_version WHERE version = 1)
BEGIN
    INSERT INTO schema_version(version, description)
    VALUES (1, 'Initial revenue processing engine schema');
END
GO
