"""
The built-in suppliers: one entry per supplier, each a profile plus a column map.

The app adds every entry a database has not been offered yet when it starts
(engine/supplier_presets.add_missing_suppliers), so adding a supplier for
every environment is: add an entry here, test it locally, deploy.

An entry is only ever *added*. A supplier that already exists is left exactly
as it is, so later changes to its entry here do not reach a database that
already has it: make those in Admin > Suppliers / Column Maps.

To add a supplier, append an entry to CATALOG:

    {
        "profile": dict(
            name="Acme Supply",                     # as it should appear in the app; must be unique
            description="What the file is and anything unusual about it.",
            contract_id=None,                       # written to every Upload row's Contract ID
            payor_filter_name="Acme",               # the payor name on the payment ledger
            skip_rows_where_col_null="Admin Fee",   # a column only total/summary rows leave blank
            # Only when not the default: header_row (0-based, default 0), sheet_name,
            # max_read_columns, fee_rate, job_type, identity_mode, volume_mode.
        ),
        "column_map": [
            # (header in the supplier's file, canonical field, required)
            ("Facility Name", "customer_name", True),
            ("Admin Fee",     "fee_amount",    True),
        ],
    },

Profile keys are supplier_profile columns (db/schema.sql); those left out take
the defaults in engine/supplier_presets. Canonical fields are listed in
engine/constants.py. A header written "contains:Some Text" matches any column
whose name contains that text (for headers that change every file).

How each supplier identifies a facility:
  - Entity code or Salesforce Account ID per row (matched exactly, before any
    name matching): Viscot, Zier, Bon Secours, Harbinger Medical, Propio, CME,
    Carolon, Labcorp, Medline (GPO ID).
  - Name and location only (fuzzy matching, more review): Guerbet (plus its JDE
    customer number), Electro Medical, Medegen, Airgas, WellLink, Amerisource,
    Avel Med, Henry Schein.
"""

GUERBET = {
    "profile": dict(
        name="Guerbet",
        description="Guerbet LLC — contrast media / imaging agents. Monthly remittance ledger.",
        contract_id="800o0000000LbmU",
        skip_rows_where_col_null="JDE Customer Number",
        payor_filter_name="Guerbet",
    ),
    # Covers both column name variations seen across months. (Headers are compared without case,
    # so "process_date" needs no entry of its own.)
    "column_map": [
        ("Process_date",                "process_date",     True),
        ("JDE Customer Number",         "jde_number",       True),
        ("Customer_Name",               "customer_name",    True),
        ("Address_Line_1",              "address",          False),
        ("City",                        "city",             False),
        ("State",                       "state",            False),
        ("ZIP Code",                    "zip",              False),
        ("Rebate_Net_Sales_Dollars",    "sales_amount",     False),
        ("Rebate Sales",                "sales_amount",     False),
        ("Admin Fee",                   "fee_amount",       True),
        ("Fee",                         "fee_amount",       True),
        ("Product_Line_Desc",           "product_line",     False),
        ("Contract Number",             "contract_number",  False),
    ],
}

MEDLINE = {
    "profile": dict(
        name="Medline",
        description="Medline — item-level invoice lines (one row per invoice line). Facilities are matched to "
                    "members by GPO ID, Medline account number history and name/location (member matching); "
                    "lines roll up to one row per facility per month (Volume = extended price, Total Revenue = "
                    "GPO fee). Switch identity_mode to gpo_key to verify GPO IDs against a loaded GPO key instead.",
        contract_id="AL-DS-001",
        payor_filter_name="Medline",
        # Only the grand-total row at the bottom has no invoice number. (Not the account number: an
        # invoice line missing its account number must reach the exceptions report, not be stripped.)
        skip_rows_where_col_null="InvoiceNumber",
        # What Medline runs today. gpo_key verification is built and tested, but not switched on yet.
        identity_mode="member_match",
        volume_mode="sum",
    ),
    # Headers of the mock file (scripts/make_medline_mock.py), modelled on Medline's 22-column file.
    # TODO(real data): confirm against a real Medline file.
    "column_map": [
        ("Medline Account #", "jde_number"),
        ("Account Name", "customer_name"),
        ("Account Street", "address"),
        ("Account City", "city"),
        ("Account State", "state"),
        ("Account Zip", "zip"),
        ("GPO ID", "entity_code_hint"),
        ("InvoiceDate", "process_date"),
        ("Extended Price Amount", "sales_amount"),
        ("GPO Fee Amount", "fee_amount"),
        ("ProductDivisionCode", "product_line"),
    ],
}

_ROW_LEVEL = [
    {
        "profile": dict(
            name="Viscot",
            description="Viscot / Viscot Medical — surgical marking products. "
                        "Premier Entity Code supplied per row (Alliant template).",
            contract_id=None,
            revenue_type="Admin Fee",
            keep_return_default="Keep",
            header_row=0,
            sheet_name=None,
            skip_rows_where_col_null="Total Revenue",
            payor_filter_name="Viscot",
        ),
        "column_map": [
            ("Premier Entity Code", "entity_code_hint", False),
            ("Facility",            "customer_name",    True),
            ("Contract ID",         "contract_number",  False),
            ("Volume",              "sales_amount",     False),
            ("Total Revenue",       "fee_amount",       True),
            ("Earned Period",       "process_date",     True),
        ],
    },
    {
        "profile": dict(
            name="Zier",
            description="Zier / Zier Inc — Salesforce Account ID supplied directly "
                        "per row (Alliant template); typically one lump-sum line.",
            contract_id=None,
            revenue_type="Admin Fee",
            keep_return_default="Keep",
            header_row=0,
            sheet_name=None,
            skip_rows_where_col_null="Total Revenue",
            payor_filter_name="Zier",
        ),
        "column_map": [
            ("Premier Entity Code", "entity_code_hint", False),
            ("Facility",            "account_id_hint",  False),
            ("Contract ID",         "contract_number",  False),
            ("Volume",              "sales_amount",     False),
            ("Total Revenue",       "fee_amount",       True),
            ("Earned Period",       "process_date",     True),
        ],
    },
    {
        "profile": dict(
            name="Bon Secours",
            description="Bon Secours Mercy Health — supplier rebate ledger with "
                        "Alliant Entity Code supplied per row.",
            contract_id=None,
            revenue_type="Admin Fee",
            keep_return_default="Keep",
            header_row=0,
            sheet_name=None,
            skip_rows_where_col_null="Facility_Name",
            payor_filter_name="Bon Secours",
        ),
        # Header names vary slightly month to month — both variants are mapped;
        # file_reader.py silently ignores whichever set isn't present in a given file.
        # Fee formula confirmed by Brandi: Alliant money paid = FBO Fee Share =
        # Admin_Fee x FBO Fee Share %. The file already carries the pre-computed
        # "FBO Fee Share" column, so that is mapped straight to fee_amount rather
        # than recomputing from Admin_Fee (which also avoids the trailing
        # grand-total row, which has no Facility_Name and is dropped by
        # skip_rows_where_col_null, but does have a non-null Admin_Fee).
        "column_map": [
            ("Entity_Code",           "entity_code_hint", False),
            ("Facility Entity Code",  "entity_code_hint", False),
            ("Facility_Name",         "customer_name",    True),
            ("Facility Name",         "customer_name",    True),
            ("St",                    "state",            False),
            ("State",                 "state",             False),
            ("Contract_ID",           "contract_number",  False),
            ("Contract ID",           "contract_number",  False),
            ("Earned_Period",         "process_date",     True),
            ("Earned Period",         "process_date",     True),
            ("Total Sales",           "sales_amount",     False),
            ("Sales",                 "sales_amount",     False),
            ("FBO Fee Share",         "fee_amount",       True),
            ("FBO Fee Share $",       "fee_amount",       True),
        ],
    },
    {
        "profile": dict(
            name="Harbinger Medical",
            description="Harbinger Medical — Premier Entity Code (as GPO ID) "
                        "supplied per row; earned period as quarter label (e.g. 'Q4 2025').",
            contract_id=None,
            revenue_type="Admin Fee",
            keep_return_default="Keep",
            header_row=0,
            sheet_name=None,
            skip_rows_where_col_null="Admin Fee",
            payor_filter_name="Harbinger",
        ),
        "column_map": [
            ("GPO ID / Premier Entity Code",   "entity_code_hint", False),
            ("Facility Name",                  "customer_name",    True),
            ("Facility State",                 "state",            False),
            ("Facility Zip",                   "zip",              False),
            ("Contract #",                     "contract_number",  False),
            ("Sales Volume",                   "sales_amount",     False),
            ("Admin Fee",                      "fee_amount",       True),
            ("Date of Sale / Earned Period",   "process_date",     True),
        ],
    },
    {
        "profile": dict(
            name="Propio",
            description="Propio Language Services — item-level invoice detail; "
                        "Facility Premier Entity Code supplied per row.",
            contract_id=None,
            revenue_type="Admin Fee",
            keep_return_default="Keep",
            header_row=0,
            sheet_name=None,
            skip_rows_where_col_null="Administration_Fee_Amount",
            payor_filter_name="Propio",
        ),
        "column_map": [
            ("Facility_Premier_Entity_Code", "entity_code_hint", False),
            ("Facility_Name",                "customer_name",    True),
            ("Facility_City",                "city",             False),
            ("Facility_State",               "state",            False),
            ("Facility_Zip_Code",            "zip",              False),
            ("Premier_Agreement_#",          "contract_number",  False),
            ("Invoice_Date",                 "process_date",     True),
            ("Total_Sales_Dollars",          "sales_amount",     False),
            ("Administration_Fee_Amount",    "fee_amount",       True),
        ],
    },
    {
        "profile": dict(
            name="Electro Medical",
            description="Electro Medical Systems — item-level invoice detail, "
                        "matched purely by facility name + city/state/zip.",
            contract_id=None,
            revenue_type="Admin Fee",
            keep_return_default="Keep",
            header_row=0,
            sheet_name=None,
            skip_rows_where_col_null="Administration_Fee_Amount",
            payor_filter_name="Electro Medical",
        ),
        "column_map": [
            ("Facility_Name",             "customer_name",   True),
            ("Facility_City",             "city",            False),
            ("Facility_State",            "state",           False),
            ("Facility_Zip_Code",         "zip",             False),
            ("Contract_#",                "contract_number", False),
            ("Invoice Date",              "process_date",    True),
            ("Total_Sales_Dollars",       "sales_amount",    False),
            ("Administration_Fee_Amount", "fee_amount",      True),
        ],
    },
    {
        "profile": dict(
            name="Medegen",
            description="Medegen — item-level invoice detail, matched purely "
                        "by member name + city/state.",
            contract_id=None,
            revenue_type="Admin Fee",
            keep_return_default="Keep",
            header_row=0,
            sheet_name=None,
            skip_rows_where_col_null="Admin Fee $",
            payor_filter_name="Medegen",
        ),
        "column_map": [
            ("Member Name",          "customer_name",   True),
            ("Member City",          "city",            False),
            ("Member State",         "state",           False),
            ("ROI Contract Number",  "contract_number", False),
            ("Period Start Date",    "process_date",    True),
            ("Sales",                "sales_amount",    False),
            ("Admin Fee $",          "fee_amount",       True),
        ],
    },
    {
        "profile": dict(
            name="CME",
            description="CME (Continuing Medical Education / medical supplies) — "
                        "small ledger, Entity Code supplied per row, no date "
                        "column (earned period comes from the filename date). "
                        "fee_amount is the file's own pre-computed 'total due' "
                        "(= Admin Fee=.5% on non-contracted sales + Rebate=1.5% "
                        "on total services, both already summed by the supplier).",
            contract_id=None,
            revenue_type="Admin Fee",
            keep_return_default="Keep",
            header_row=1,
            sheet_name=None,
            skip_rows_where_col_null="total due",
            payor_filter_name="CME",
        ),
        "column_map": [
            ("Entity Codes",               "entity_code_hint", True),
            ("Customer",                   "customer_name",    True),
            ("Total NON CONTRACTED SALES", "sales_amount",     False),
            ("total due",                  "fee_amount",       True),
        ],
    },
    {
        "profile": dict(
            name="Airgas",
            description="Airgas — item-level rebate detail on the 'ZNA_ITEMDETAILS' "
                        "sheet (the 'SUMMARY' sheet is a by-region pivot with no "
                        "facility names and is not used). Real header is row 2 "
                        "(0-indexed 1) — row 1 is a title/spacer row. 'Rebate $' "
                        "is the supplier's own pre-computed per-line fee; reconciles "
                        "to the penny against the file's deposit amount.",
            contract_id=None,
            revenue_type="Admin Fee",
            keep_return_default="Keep",
            header_row=1,
            sheet_name="ZNA_ITEMDETAILS",
            skip_rows_where_col_null="Payer Name",
            payor_filter_name="Airgas",
        ),
        "column_map": [
            ("Payer Name",     "customer_name",   True),
            ("Ship-To City",   "city",            False),
            ("Ship-To State",  "state",           False),
            ("Billing Date",   "process_date",    True),
            ("Extended Price", "sales_amount",    False),
            ("Rebate $",       "fee_amount",      True),
        ],
    },
    {
        "profile": dict(
            name="WellLink",
            description="WellLink — quarterly Primary Sponsor Detail. Uses "
                        "'Sheet3' (a clean tabular restatement of Sheet1's "
                        "facility+line-item layout); Sheet1/Sheet2 are the same "
                        "data in a messier multi-row-per-facility / pivot form "
                        "and are not used. Real header is row 7 (0-indexed 6). "
                        "'Admin Fee' is the supplier's own pre-computed per-line "
                        "fee; sums to $53.7966 vs. the file's $53.80 deposit "
                        "(a $0.0034 rounding gap, immaterial).",
            contract_id=None,
            revenue_type="Admin Fee",
            keep_return_default="Keep",
            header_row=6,
            sheet_name="Sheet3",
            skip_rows_where_col_null="Facility",
            payor_filter_name="WellLink",
        ),
        "column_map": [
            ("Facility",         "customer_name",    True),
            ("Contract Number",  "contract_number",  False),
            ("Sale Date",        "process_date",     True),
            ("Volume",           "sales_amount",     False),
            ("Admin Fee",        "fee_amount",       True),
        ],
    },
    {
        "profile": dict(
            name="Carolon",
            description="Carolon — supplier rebate ledger. Column layout is "
                        "non-standard: the header labels 'Total Revenue' and "
                        "'Volume' are swapped (D=volume, C=blank), and the "
                        "actual admin fee sits in an unlabelled trailing column "
                        "(U, pandas 'Unnamed: 20') = volume × rate. The "
                        "'Contract ID' column is really the PEC/entity code. "
                        "max_read_columns=22 avoids reading 16K stray-fill "
                        "columns on some files.",
            contract_id="AL-NS-008",
            revenue_type="Admin Fee",
            keep_return_default="Keep",
            header_row=0,
            sheet_name=None,
            skip_rows_where_col_null="Facility ID",
            payor_filter_name="Carolon",
            max_read_columns=22,
        ),
        "column_map": [
            ("Facility ID",   "customer_name",     True),
            ("Contract ID",   "entity_code_hint",  True),
            ("Volume",        "contract_number",   False),
            ("Total Revenue", "sales_amount",      False),
            ("Unnamed: 19",   "product_line",      False),
            ("Unnamed: 20",   "fee_amount",        True),
        ],
    },
    {
        "profile": dict(
            name="Amerisource",
            description="Amerisource (AmerisourceBergen) — rebate summary, "
                        "matched purely by customer name (no entity code, "
                        "no city/state). Real header is row 2 (0-indexed 1). "
                        "The fee column's name varies by file — seen as "
                        "'Actual Rebate $' on older deposits and 'Rebate "
                        "Amount' on newer ones (both mapped; whichever is "
                        "present in a given file is used). Newer files also "
                        "carry a duplicate ' Final Rebate' column with the "
                        "identical value — deliberately NOT mapped, since "
                        "mapping two source columns to the same canonical "
                        "field when both are present in one file produces a "
                        "duplicate-named column and breaks the sum. "
                        "Reconciles to the penny against the deposit when "
                        "the customer-name match rate is high; roster "
                        "coverage for Amerisource facility names is "
                        "currently partial (~60% matched on the sample "
                        "file) and may need alias cleanup. No date column — "
                        "earned period comes from the filename date.",
            contract_id=None,
            revenue_type="Admin Fee",
            keep_return_default="Keep",
            header_row=1,
            sheet_name=None,
            skip_rows_where_col_null="Customer Descr.",
            payor_filter_name="Amerisource",
        ),
        "column_map": [
            ("Customer Descr.", "customer_name",  True),
            ("Net Sales",       "sales_amount",   False),
            ("Actual Rebate $", "fee_amount",     True),
            ("Rebate Amount",   "fee_amount",     True),
        ],
    },
    {
        "profile": dict(
            name="Avel Med",
            description="Avel Med — quarterly revenue-share ledger, matched "
                        "purely by customer name (the name string embeds a "
                        "GPO code prefix, e.g. 'SCHLEI100 Schleicher County "
                        "Medical Center' — fuzzy matcher tolerates the extra "
                        "token but this is a known risk to watch). Real "
                        "header is row 2 (0-indexed 1). 'Rev Share amount' is "
                        "the supplier's own pre-computed per-line fee; the "
                        "file also carries a trailing 'Cumulative Quarterly "
                        "Balance for customer' column (a repeated constant, "
                        "not per-line — not used) and a trailing total row "
                        "with a blank Customer, which skip_rows_where_col_null "
                        "drops (without it the total row double-counts the "
                        "deposit).",
            contract_id=None,
            revenue_type="Admin Fee",
            keep_return_default="Keep",
            header_row=1,
            sheet_name=None,
            skip_rows_where_col_null="Customer ",
            payor_filter_name="Avel Med",
        ),
        "column_map": [
            ("Customer ",                              "customer_name", True),
            ("Invoice Date",                            "process_date",  True),
            ("Service Fee subject to Rev share",        "sales_amount",  False),
            ("Rev Share amount",                        "fee_amount",    True),
        ],
    },
    {
        "profile": dict(
            name="Henry Schein",
            description="Henry Schein — large item-level invoice detail, "
                        "matched on Ship To name + city/state (more granular "
                        "than Bill To). 'Fee Amount' is the supplier's own "
                        "pre-computed per-line fee; reconciles to the penny "
                        "against the file's deposit amount. The single data "
                        "sheet is named after the fiscal quarter (Q2, Q4, "
                        "...) and varies per file, so sheet_name=None reads "
                        "whichever single sheet is present.",
            contract_id=None,
            revenue_type="Admin Fee",
            keep_return_default="Keep",
            header_row=0,
            sheet_name=None,
            skip_rows_where_col_null="Ship To Name",
            payor_filter_name="Henry Schein",
        ),
        "column_map": [
            ("Ship To Name",  "customer_name",  True),
            ("Ship To City",  "city",           False),
            ("Ship To State", "state",          False),
            ("Invoice Date",  "process_date",   True),
            ("Sales",         "sales_amount",   False),
            ("Fee Amount",    "fee_amount",     True),
        ],
    },
    {
        "profile": dict(
            name="Labcorp",
            description="Labcorp — quarterly per-facility revenue report. "
                        "'GPO Member Number' is a real Premier/Alliant "
                        "Entity Code (Tier 0 fast path). Real header is row "
                        "6 (0-indexed 5); the single data sheet is named "
                        "after the quarter (e.g. '3Q25 Alliant Purchasing') "
                        "and varies per file, so sheet_name=None reads "
                        "whichever single sheet is present. The file has no "
                        "per-row fee column — only a per-row revenue column "
                        "whose name embeds the quarter/year (e.g. '3Q 2025 "
                        "Total Revenue') and changes every file, matched via "
                        "the 'contains:' pattern rule. fee_rate=0.03 derives "
                        "fee_amount = sales_amount * 0.03, matching the flat "
                        "rate stated directly on the ledger ('3% Admin. Fee "
                        "due'); reconciles to the penny on both sample "
                        "files. The revenue also comes one column per month "
                        "('Apr-26 CM Collected Revenue:'): the 'monthly:' "
                        "rule gives one row per account per month, earned "
                        "in that month, instead of one for the quarter.",
            contract_id=None,
            revenue_type="Admin Fee",
            keep_return_default="Keep",
            header_row=5,
            sheet_name=None,
            skip_rows_where_col_null="labcorp Account Name",
            payor_filter_name="Labcorp",
            fee_rate=0.03,
        ),
        "column_map": [
            ("GPO Member Number",     "entity_code_hint", False),
            ("labcorp Account Name",  "customer_name",    True),
            ("Report City",           "city",              False),
            ("Report St",             "state",             False),
            ("contains:Total Revenue", "sales_amount",     True),
            ("monthly:Collected Revenue", "sales_amount",  False),
        ],
    },
]


# Order matters only for a new database: suppliers get their ids in this order.
CATALOG = [GUERBET, *_ROW_LEVEL, MEDLINE]
