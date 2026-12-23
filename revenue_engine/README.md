# Alliant Revenue Processing Engine

A **supplier-agnostic revenue reconciliation engine** for Alliant Purchasing Solutions. Extends Brandi's Guerbet prototype into a common platform that can process remittance files from any configured supplier.

---

## What It Does

1. **Reads** raw supplier remittance files (XLSX, CSV) — any format; several files for one month are combined into one job, and duplicate rows across them are reported (never removed). XLSX is read row by row, so a month split into several 1M-row files fits in memory (about 1.2 GB peak for a 1M-row file); each file must be under `MAX_UPLOAD_MB` (default 200; a 1M-row Medline file is about 95 MB)
2. **Maps** supplier-specific column names to canonical fields via a configurable column map
3. **Identifies** each row's facility: either matches it to the Alliant member database (5-tier geographic + fuzzy name engine), or, for suppliers like Medline, verifies the GPO ID against the supplier's key file (account number + name + address)
4. **Aggregates** matched revenue to one row per entity code (PEC) per earned period
5. **Resolves** Salesforce Payment IDs from the payment ledger (for reference: the Upload template leaves Payment ID blank)
6. **Produces** a 4-tab Salesforce-ready XLSX (Upload, Validation, Unmatched, JDE Mapping) and an exceptions report, written as new timestamped files to an output folder
7. **Checks** on every run that input totals = output + exceptions
8. **Queues** unmatched customers for human review — with fuzzy suggestions and alias creation

---

## Architecture

One deployable: a FastAPI service that serves a React single-page app on the same origin (`DEPLOYMENT.md` at the repo root explains why).

```
browser ──► React SPA (frontend/, built to frontend/dist)
              │  TanStack Query + typed client generated from openapi.json
              ▼
            FastAPI (api/)          HTTP: routing, validation, problem+json errors,
              │                     uploads, background jobs, serves the SPA
              ▼
            core/                   use cases (list jobs, approve a review item, save a rule…)
              │                     framework-free
              ▼
            engine/                 matching pipeline, exporter, DB dialect shims
              ▼
            SQLite (local) / Azure SQL (production)
```

```
revenue_engine/
├── api/                  FastAPI app: main.py, routers/, errors.py (RFC 7807), background.py, spa.py
├── core/                 Use cases called by the API (no HTTP)
├── models/               Pydantic v2 request/response models (the API contract)
├── engine/               Processing pipeline: file_reader, member_matcher, processor, exporter, db
├── db/                   schema.sql (SQLite) and schema_mssql.sql (Azure SQL); keep them in sync
├── frontend/             React 19 + TypeScript (strict) + Mantine + TanStack Query + Zustand (Vite)
│   ├── src/api/          Typed client (client.ts) and generated schema.d.ts
│   ├── src/app/          Providers and the route tree (pages load lazily)
│   ├── src/pages/        One folder per page; Admin tabs under pages/admin/
│   ├── src/components/   Shared building blocks (DataTable, MemberPicker, FileDropzone…)
│   ├── src/queries/      Query options and the query-key factory
│   ├── src/stores/       Zustand slices + README.md (where every piece of state lives)
│   └── e2e/              Playwright specs (npm run e2e)
├── scripts/              Seeds, OpenAPI export, SQL Server smoke check, regression scripts
├── tests/                pytest: engine, core, API, SQL dialect
├── infra/                deploy.sh + main.bicep (Azure Container Apps)
├── Dockerfile            Node build stage → Python runtime serving API + SPA on :8501
└── docker-compose.yml    Local dev: API with reload + Vite dev server
```

Where state lives in the UI (server data in TanStack Query, selections in the URL, drafts in Zustand) is documented in `frontend/src/stores/README.md`.

---

## Database Schema

Adapted from `alliant-purchasing-solutions` (same architectural patterns, adapted for revenue):

| Table | Purpose | Equivalent in purchasing-solutions |
|---|---|---|
| `supplier_profile` | One row per supplier | `import_profile` |
| `supplier_column_map` | Column name → canonical field | `column_mapping` |
| `member` | Alliant member / facility master | `company` |
| `member_alias` | Alternate names for members | `company_alias` |
| `payment_ledger` | Deposit amount → SF Payment ID | *(new)* |
| `revenue_job` | One row per processing run (one or more files) | `import_job` |
| `revenue_job_file` | The source files of a job | *(new)* |
| `gpo_key_entry` | Supplier key: account → correct GPO ID (`identity_mode = 'gpo_key'`) | *(new)* |
| `revenue_row` | One row per line in supplier file | `import_row` |
| `member_review_item` | Unmatched customers needing review | `review_item` |
| `revenue_output_row` | Aggregated (PEC × month) output | *(new)* |
| `jde_member_history` | Persistent JDE→member mapping | *(new — replaces "previous file" pattern)* |
| `exception` | Processing warnings and errors | `exception` |
| `export_file` | Every output file written (never overwritten) | `export_file` |

---

## Getting Started

Requires Python 3.12 and Node ≥ 22.22.2 (`frontend/.nvmrc`).

```bash
cd revenue_engine
make install                       # .venv with runtime + dev deps
(cd frontend && npm ci)
make seed                          # create data/revenue.db with the built-in suppliers + Medline's mock GPO key
```

Optionally load real reference data (and link Guerbet's known aliases):

```bash
.venv/bin/python scripts/seed_guerbet.py \
    --account-list "../Uploads/Account List.xlsx" \
    --ledger "../Uploads/Ledger.xlsx"
```

Run it (two terminals):

```bash
make api      # FastAPI on :8000 (docs at /api/docs)
make web      # Vite on :5173, proxying /api to :8000
```

…or everything in Docker with hot reload: `docker compose up`. The production image: `make docker-run` (http://localhost:8501).

First-time setup in the UI:

- **Admin › Members**: load `Account List.xlsx`
- **Admin › Payment Ledger**: load `Ledger.xlsx`
- **Admin › Suppliers**: check the supplier profiles
- **Upload**: upload a supplier file (supplier and date are inferred from the file name)

### Tests and checks

| Command | What |
|---|---|
| `make test` | pytest (engine, core, API, SQL dialect) |
| `cd frontend && npm test` | Vitest component tests |
| `cd frontend && npm run e2e` | Playwright against the production build on a fresh synthetic DB |
| `make check` | Everything `deploy.sh` gates on (pytest, OpenAPI snapshot, frontend types/typecheck/lint/format/tests/build) |
| `make check-mssql` | The core flows against a throwaway SQL Server 2022 container |

### Regenerating the API types

The frontend never hand-writes API types. After changing a Pydantic model or a route:

```bash
cd frontend && npm run api:sync   # = make openapi (writes ../openapi.json) + npm run api:types
```

Commit `openapi.json` and `src/api/schema.d.ts` together; `make check` fails if either is stale.

### Adding a page

1. **API first.** Add the use case in `core/`, the models in `models/`, the route in `api/routers/` (declare its error statuses with `problems(...)`), and a pytest. Then `npm run api:sync`.
2. **Queries.** Add keys to `src/queries/keys.ts` and query options next to the others in `src/queries/` (`queryOptions({ queryKey, queryFn: () => unwrap(api.GET(...)) })`). Mutations invalidate by key prefix; see the table in `src/stores/README.md`.
3. **Page.** Create `src/pages/<name>/<Name>Page.tsx`. Compose Mantine plus `src/components/` (`DataTable`, `StatCard`, `EmptyState`, `QueryError`, `FileDropzone`, `MemberPicker`). Handle loading (skeleton), empty, error (`QueryError` with retry) and populated states. Forms use `@mantine/form` + a Zod schema (`schemaResolver`) and `applyServerErrors` for 422s.
4. **State.** Selected ids and filters go in the URL (`useSearchParamState`, names in `searchParamNames`). Only drafts that must outlive the component go in a Zustand slice (add it to `src/stores/` and the README mapping).
5. **Route.** Add the path to `src/lib/routes.ts`, a lazy entry in `src/app/routes.tsx` (`lazy: page(() => import('@/pages/...'), 'NamePage')`), and a nav item in `components/layout/AppLayout.tsx` if it's top-level.
6. **Tests.** A Vitest file next to the page (`renderRoute('/path')` + `stubFetch({...})`), and a Playwright step in `e2e/` if it's a critical path.

---

## Matching Logic (member_match)

`MemberMatcher.match` (`engine/member_matcher.py`) applies these steps in order, stopping at the first match. Thresholds are per-supplier settings on `supplier_profile`.

| Step | Strategy | Threshold | Notes |
|---|---|---|---|
| 0 | **Salesforce Account ID** | Exact | Only when the file carries one |
| 1 | **JDE number** | Exact | `jde_member_history` from earlier jobs, or an alias with a JDE number. If the GPO ID fits the row but points to a different member, the row goes to review with both (`jde_gpo_conflict`) |
| 2 | **GPO ID (entity code hint)** | Name ≥ `gpo_id_min_name_score` (50), or street + ZIP | Picks a ship-to site (below). A GPO ID that doesn't fit the row is ignored and the later steps run. If they find nothing, the row goes to review (`gpo_id_conflict`) |
| 3 | **Alias Lookup** | Exact | Known alternate names (e.g., "OH MUHLENBERG LLC" → Owensboro Health) |
| 4 | **ZIP + State** | 75 | Fuzzy name within ZIP+State filtered candidates (street rules below) |
| 5 | **City + State** | 75 | Fuzzy name within City+State filtered candidates (street rules below) |
| 6 | **State Only** | 80 | Review suggestions only, never an automatic match |
| 7 | **Nationwide** | 85 | Review suggestions only — only for names > 5 characters |

**Names** are compared after `normalizer.normalize_name`: upper case, `&` → AND, legal suffixes (INC, LLC, ...) removed, and abbreviations expanded from `engine/name_abbreviations.py` (HH → HOME HEALTH, HOSP → HOSPITAL, MC → MEDICAL CENTER, ST → SAINT). **Addresses** use `normalizer.normalize_address` (`engine/address_abbreviations.py`: STREET → ST, SUITE/`#` → STE, EAST → E) and **ZIPs** `normalizer.normalize_zip` (five digits, leading zeros put back). gpo_key verification uses the same three functions, still with exact comparison.

**Street rules in steps 4-5**, when both the row and the member have a street:
- street + ZIP equal: a weaker name is enough (`fuzzy_street_name_threshold`, 60), and a name contained in a longer one counts (`token_set_ratio`), e.g. "BRANNOCK HOSPITAL" for "Margaret Brannock Memorial Hospital". Method `zip_state_street` / `city_state_street`.
- different streets: only a near-exact name matches (`fuzzy_strong_name_threshold`, 95). A name at the step's threshold becomes a review suggestion (`fuzzy_suggestion`), so "SAINT ELIAS" no longer matches "Saint Hilda" next door.
- no street on either side: the step's threshold matches, as before.

**Confidence and review.** Every match has a method and a confidence (`match_score`): 100 for steps 0-3, the name score for steps 4-5, at least 90 when street + ZIP confirm it. Below `auto_match_min_confidence` (80) the row goes to review instead (`low_confidence`). A review item shows up to three candidates with their name score and which fields agree (name, street, ZIP, JDE #, GPO ID), and why it's there (`review_reason`). Approving one saves the file's name as an alias (`member_alias.source` = the supplier) and the JDE number (`record_jde_match`), so the next file matches the account at step 1. "Not a member" is remembered per supplier (`non_member`): the account's rows are set aside (`not_a_member`, on the exceptions report) and it doesn't come back for review.

Matched JDE numbers are **persisted to the database** (`jde_member_history`), so later jobs match those accounts at step 1, across any number of months.

### Identity modes

- `member_match`: the steps above; unmatched rows go to the Review queue.
- `gpo_key`: the file's account is looked up in the supplier's GPO key (`engine/gpo_key.py`); rows that don't verify go to the exceptions report.
- `gpo_key_then_member`: `gpo_key` first. Rows the key rejects because the account isn't in it, has no number, or its name or address doesn't agree go through member matching and land in the Review queue, **never auto-matched**, with the key's reason on the item. Ambiguous key entries and entries without a GPO ID stay on the exceptions report.

`scripts/member_quality_diagnostics.py` reports, counts only, on the member master: shared entity codes by primary flag, duplicates and near-duplicates, missing or unreadable fields, and members without a Premier code.

### Entity codes and ship-to sites

- **The entity code** is the member's Premier entity code when it has one, otherwise its Alliant entity code (`engine/member_loader.py`, `entity_code = pec if pec else alliant`). The Salesforce upload's Facility ID uses the same code.
- **One entity code can cover several sites.** A health system's primary facility and its ship-to locations (pharmacy, dock, home health office) are separate Salesforce accounts, so they are separate `member` rows that share the code. Exactly one of them should be flagged primary (`member.is_primary_site`, from the Account List's primary-site column; NULL when the list doesn't say).
- **Picking the site** (`_pick_site`), when a code covers several members:
  1. The one site whose street + ZIP equal the row's, after normalizing (USPS abbreviations and unit words spelled one way: `normalizer.normalize_address`, table in `engine/address_abbreviations.py`). Match method `entity_code_site_address`.
  2. Otherwise the one site flagged primary: `entity_code_primary_site`.
  3. Otherwise (no site, or more than one, flagged primary) the row goes to review instead of guessing: `entity_code_no_primary`.
     Until the Account List has been reloaded with its primary-site column (no member in the database has a primary flag yet), the row keeps the previous behaviour instead: the last site loaded, as `entity_code_unflagged_site`, and the job log says how many rows that affected.

  A code with a single member is `entity_code_exact`.
- **Sites are never merged.** The Account List loader keys members by Salesforce Account ID. A row without one is keyed by name + entity code + state + street + ZIP (`member_loader._identity`), so sites that share a code, and even a name, stay separate members on every reload. The tests are in `tests/test_entity_code_sites.py`.

---

## Adding a New Supplier

### Via Admin UI

1. Go to **Admin › Suppliers** and click **Add supplier**
2. Fill in: name, Salesforce contract ID, revenue type, payor filter name (fee rate and fuzzy thresholds are under "Fee rate and fuzzy-match thresholds")
3. Go to **Admin › Column Maps** and select the new supplier
4. Upload a sample file to **auto-infer column mappings**, then review and save
5. For a pivot/aggregate workpaper (job type `pivot_allocation`), set up its rules in **Admin › Tier C Rules**

### Layouts that are not a plain header-plus-rows sheet

Fake examples of each are in `samples/layouts/` (`python scripts/make_layout_samples.py` rewrites them).

- **Report-style sheet** (title rows above the table, totals and a fee percentage below it; `Lakeshore Fire Supply … Ledger.xlsx`). The header row is found automatically: if the supplier's header row setting doesn't hold the mapped columns, the first 50 rows are searched for the row that does, and the job notes which row was used. "Auto-infer column mappings" looks for the header row the same way. Set **Skip rows where column is blank** to the ID column so the total lines under the table are left out, and the supplier's **fee rate** (e.g. 0.03) when the file has sales but no fee per row. The rate printed in the file is not read. Rows without a date are earned in the first month of the run's timeframe.
- **Wide item-level detail** (`Brightwell Labs … Ledger.xlsx`). An ordinary row-level file: map the columns, the lines roll up per facility and month. Wrapped headers (line breaks inside the header cell) match the same mapping.
- **Bank deposit files** (`Northwind Dental … Ledger.csv`, one ACH credit; `Bank Transaction Search ….xlsx`, two rows per deposit and several payors). They have no facilities, so the supplier is a `pivot_allocation` (Tier C) supplier: add an extraction rule with method `header_column_sum`, **Column header** `Amount` and **Only rows mentioning** the payor name as the bank writes it (e.g. `NORTHWIND DENTAL`), then allocation rules for who receives the money. A row's description line counts as part of the row. A file that never mentions the payor books nothing and logs an error on the job. CSV files work for Tier C suppliers too.

### Via config (`engine/supplier_catalog.py`)

A supplier is a profile plus a column map. The built-in ones are the entries of `CATALOG` in `engine/supplier_catalog.py`, and **the app adds the ones its database doesn't have yet every time it starts** (`add_missing_suppliers` in `engine/supplier_presets.py`). To add a supplier in every environment: append an entry (the file's docstring has a template), test it locally, deploy. There is no seed step to run against the database.

- Entries are only ever added. A supplier that already exists is left exactly as it is, so settings changed in Admin are kept, and a later change to an existing entry does not reach a database that already has that supplier: make it in Admin › Suppliers / Column Maps.
- Each entry is offered to a database once (table `supplier_catalog_entry`), so a supplier renamed in Admin does not come back under its catalog name.
- `SEED_SUPPLIERS=0` turns this off (the tests and the Playwright suite use it). `scripts/seed_suppliers.py` does the same thing from the command line, for a database the app hasn't started on.

Relevant profile settings:

- `identity_mode`: `member_match` (default), `gpo_key` (verify the GPO ID against a key file; load it with `scripts/seed_admin_fee_suppliers.py --gpo-key`, `scripts/load_gpo_key.py`, or Admin › Suppliers › Edit) or `gpo_key_then_member` (see Identity modes above). A supplier is switched to a key mode only once its key has loaded (the catalog adds it in `member_match`); a key without the ZIP column is loaded street-only. At startup the API logs a warning for any supplier in a key mode with no key.
- Matching thresholds: `fuzzy_*_threshold`, `fuzzy_strong_name_threshold`, `fuzzy_street_name_threshold`, `auto_match_min_confidence`, `gpo_id_min_name_score` (Admin › Suppliers › Edit › Fee rate and matching thresholds). Medline's preset is `member_match` for now.
- `volume_mode`: `sum` (default) or `blank` (Volume left empty, for files that carry revenue only)
- `contract_id`: written to every Upload row's Contract ID (a contract number or a Salesforce ID)
- `skip_rows_where_col_null`: strips summary/total rows. Pick a column only summary rows leave blank, so a data row with a gap isn't stripped.

`ROLLED_UP_PLACEHOLDER` (`engine/supplier_presets.py`) is a stub for a supplier that hasn't sent a sample yet; it is not in the catalog (`scripts/seed_admin_fee_suppliers.py --include-placeholders` adds it).

---


## Member search

The member pickers (Review, Admin) search as you type. The search is answered from memory, not SQL (`core/member_search.py`): a substring search can't use an index, so in SQL each keystroke scanned the whole member table, seconds per search at 150k members on the small Azure SQL tier. The API loads the columns the search needs at startup (about 150 MB for 150k members, a few seconds, in the background) and searches them in 10 to 30 ms. Every word typed has to be in the member's name, one of its entity codes or its city; an exact entity code comes first, then names starting with the search, then names with words starting with its words.

It stays current without a restart: members created in the app are added at once, an Account List import reloads it when it finishes, and changes made outside the API process (scripts) are noticed within `MEMBER_SEARCH_RECHECK_SECONDS` (default 15) by a small count/latest-change query. This relies on the deployment's single API process (one replica, one worker).

## Output File Format

Processing writes two files to `REVENUE_OUTPUT_DIR` (default `data/outputs`; it must not be the upload folder): `<name> Processed <YYYYMMDD-HHMMSS>.xlsx` and `<name> Exceptions <timestamp>.xlsx`. A file is never overwritten; **Generate new version** on the Export page (`POST /api/jobs/{id}/outputs`) writes another pair, e.g. after review decisions. Every file is listed and downloadable on the Export page.

The processed workbook has 4 tabs matching the Guerbet prototype:

| Tab | Contents |
|---|---|
| **Upload** | 16-column Salesforce Facility Revenue template (`SF_UPLOAD_COLUMNS`) — paste directly into SF |
| **Validation** | JDE# / supplier name / PEC / Account ID / DB name / match method |
| **Unmatched** | Raw rows with no member match (for manual investigation) |
| **JDE Mapping** | JDE# → PEC → DB name (cross-reference for future months) |

Upload tab rules, the same for every supplier: Facility ID is the Premier entity code (or verified GPO ID) when there is one, else the Salesforce Account ID; Contract ID comes from the supplier profile; Payment ID and Date Received are blank (filled in from the ledger afterwards); Pmt For (Time Frame) is the timeframe entered at upload; the remaining columns stay, blank. Earned Period is the first of the month of each row's date; rows without a usable date get the first month of the run's timeframe.

**Fill in empty columns** (Export page): for any Upload column that has blank cells (Contract ID, Payment ID, Earned Period, Pmt For, Date Received, Comments, Date Refunded, Rebate Retained, Amount Retained, Retained Reason) one value can be entered per job. It is written to every blank cell of that column, never over a cell that has a value, and saving writes a new version of the output files. Date columns are real Excel dates (mm/dd/yyyy), and blank date cells carry that format too, so a date typed in later shows as a date.

The exceptions report has: **Reconciliation** (input vs output + exceptions), **Exceptions** (every row left out of the Upload tab, with the reason and source file/row), **Duplicates** (identical rows, kept and counted), **Dropped Rows** (summary/total rows stripped before processing).

---

## Revenue Reconciliation Check

Every run checks that the input totals equal the Upload tab plus the exceptions report, for revenue (fee) and volume (sales; not checked when Volume is left blank). Input is measured from the files as read; summary/total rows are reported but not counted. A difference over half a cent logs an error and the job stays in `needs_review`. The check is re-run after each review decision and stored on the job (`revenue_job.reconciliation_json`, shown on the Export page).

Separately, the engine still warns when matched revenue differs from the deposit amount parsed from the filename (`Guerbet 2025.07.02 4231.37 Ledger.xlsx` → `$4,231.37`) by more than $1.00.

---

## Relationship to alliant-purchasing-solutions

This engine follows the same architectural patterns as the purchasing normalization app:

- **Import profiles** → Supplier profiles (supplier-specific config, not code)
- **Company normalization** → Member matching (geographic + fuzzy, not just name)
- **Review queue** → Unmatched customers (sorted by revenue impact, same as spend-weighted)
- **Alias table** → Member aliases (global or supplier-scoped)
- **Job lifecycle** → Same status flow: uploaded → processing → needs_review / completed
- **Exception tracking** → Same exception table structure

The DB schema is designed to be migrated to Azure SQL (the purchasing app's DB) in the future, running as a second set of tables in the same database if desired.

---

## Onboarded Suppliers (as of this pass)

In addition to Guerbet and Medline, `engine/supplier_catalog.py` configures:

- **Tier A** (exact-match fast path via a supplier-provided Premier/Alliant
  Entity Code or Salesforce Account ID — `MemberMatcher` steps 0 and 2, ahead of
  fuzzy matching): **Viscot**, **Zier**
- **Tier B** (same Tier 0 fast path where available, falling back to the
  existing fuzzy name + geography engine): **Bon Secours**, **Harbinger
  Medical**, **Propio**, **Electro Medical**, **Medegen**

Verified against real raw ledgers in `2026 Original/2026 Complete`
(`scripts/test_tier_ab_suppliers.py`): Zier, Harbinger Medical, Propio, and
Medegen reconcile to the penny. Viscot reconciles within ~2–5%. Electro
Medical needs review-queue tuning (~70% match rate on one sample file).
**Bon Secours fee formula confirmed by Brandi**: revenue = `FBO Fee Share`
column (= `Admin_Fee × FBO Fee Share %`), mapped straight to `fee_amount`
(`scripts/test_bon_secours.py`). The December 2025 sample
(`Bon Secours 2025.12.09 132275.03 Ledger.xlsx`) sums to the $132,275.03
deposit almost exactly once the trailing grand-total row (no `Facility_Name`)
is excluded. **Match rate is not yet good enough to book from**: 717/994
rows matched (~86% of dollars) on that sample. The file has no
city/zip — only a `St` column — so unmatched facilities fall through to
state-only fuzzy matching, which can't disambiguate facilities that share a
name across a state (e.g. multiple "University Medical Center"s). Fixed
along the way: a `MemberMatcher` row-cache bug in `processor.py` where the
per-row match cache was keyed on `entity_code_hint` alone; Bon Secours
reuses the same Alliant entity code across several *different* facility
names, so the first (possibly unmatched) fuzzy result for a code was being
wrongly reused for every other row sharing it. Cache key now also folds in
customer name + state — verified no regression on Guerbet/Carolon.
Remaining Bon Secours gap needs alias curation via the review queue (same
pattern as the Electro Medical near-misses below), not a formula fix.

## Tier A/B Survey (this pass)

Surveyed every remaining un-onboarded file in `2026 Original/2026 Complete`
for facility-level rows (Tier A/B candidates) vs. true lump-sum/pivot totals
(Tier C candidates — see below).

**Onboarded**: **CME** — Entity Code per row (Tier A), `total due` column is
the supplier's own pre-computed fee (Admin Fee=.5% on non-contracted sales +
Rebate=1.5% on total services, already summed). Reconciles to the penny
against the one sample file ($345.64) — `scripts/test_tier_ab_suppliers.py`.

**Identified but NOT onboarded** — each is blocked by a real gap, not
guessed around:
- **Healthcare Procurement** — has GPO ID (entity code) and Admin Fee per
  row, but the deposit is only 50% of the sum of `ADMIN FEE` across rows
  ($9.06 vs. $18.11) — the file's own SUMMARY tab confirms a "FEE SHARE
  (50%)" split. Needs (a) a per-supplier fee multiplier, which the column
  map doesn't support today (it's direct passthrough only), and (b)
  confirmation from Brandi that 50% is the standing split, not a one-off.
- **Avel Med** — same shape of problem: `Rev Share amount` sums to exactly
  2× the deposit ($1,411.80 vs. $705.90). Needs the same multiplier
  capability + confirmation.
- **Premier** — has a genuinely clean flat `raw` sheet (Facility Entity
  Code, Facility Name, city/state/zip, Final Amount) consistent across 3
  sample periods — but that sheet covers a wider date range than the
  specific deposit (e.g. Dec file's `raw` sheet sums to $31,688 against a
  $10,414.50 deposit). Needs row-level filtering by `Rebate Payment Date`
  against the deposit period, which the column-map system doesn't support
  yet (it can select/rename columns but not filter rows by date range).
- **Amsino** (Ship-to Name/City/State per row) — sums to $4,327.56 vs.
  deposit $4,158.22, ~4% off with no obvious column-level explanation.
- **Aramark** (Customer Name/City/State per row) — neither "Rental" sheet's
  `Grand Total` column ($299k / $293k) is remotely close to the $4,654.49
  deposit; the true fee is derived some other way not visible in either
  sheet at face value.
- **Mediserve** (facility_key/city/state per row) — `net_billed` sums to
  $92,393.77 vs. a $1,365.42 deposit; the fee must be a percentage of
  net_billed or computed elsewhere, not shown directly in the one sheet
  checked.
- **Mindray, Amerisource, US Pay Group** — have facility/customer rows but
  weren't checked for reconciliation this pass (Amerisource and US Pay
  Group also lack any entity code or city/state, so would be pure
  name-only fuzzy matching — higher mismatch risk even once a formula is
  confirmed).

None of these were guessed at and onboarded — same rule as the Bon Secours
fee-formula lesson: a wrong assumption here would silently misstate real
client revenue. Each needs either a small **generic** engine capability
(row filtering by date range, or a fee multiplier field in the column map —
not per-supplier code) or Brandi's confirmation of the underlying formula
before it can be seeded.

## Tier C: Aggregate / Pivot-Workpaper Suppliers

Some supplier files have **no facility-level rows at all** — just a lump-sum
total (or a small pivot by region/contract) that a human has to manually
split across facilities. `MemberMatcher` can't help with these, so they need
a different job type, added generically (no per-supplier code):

- `supplier_profile.job_type` (`row_level` default | `pivot_allocation`) —
  the single dispatch point in `processor.py`.
- `supplier_extraction_rule` — declares *where* the total(s) live in the
  workpaper: `named_cell`, `label_lookup` (fuzzy/exact label search + row/col
  offset), `label_range_sum` (sum a column/row until blank or a stop label),
  `column_sum`, `header_column_sum` (sum the column under a header found by its text, optionally only
  the rows mentioning a text: bank deposit files), `formula` (whitelisted arithmetic over other rules' results),
  or `manual_entry` as a documented fallback for one-off layouts.
- `supplier_allocation_rule` — declares *who* gets the money: `percent`,
  `fixed_amount`, or `remainder`, against the existing `member` table.
- Implementation: `engine/pivot_extractor.py` + `engine/allocation_engine.py`.
  Allocated amounts become synthetic `revenue_row` inserts, then the existing
  `_aggregate_output()` / exporter / payment resolver run unchanged. Jobs
  land in `needs_review` (or `supplier_profile.requires_manual_confirmation`)
  for sign-off before export.

Verified with `scripts/test_tier_c_engine.py`: a synthetic fixture exercises
all 5 extraction methods plus percent/remainder allocation and reconciles
exactly, and a real file (`Komet 2025.10.29 595.76 Ledger.xlsx`,
`Alliant Rebate Summary` sheet, `label_lookup` on "Rebate $") extracts
$595.7631, matching the deposit amount in the filename. No regression on
Guerbet (same 286/287 baseline), Carolon ($1,219.79 exact), or Bon Secours
(717/994, $114,258.96 — same as before).

**Not yet done**: no real Tier C supplier is onboarded (extraction rules +
allocation rules configured) yet, because *who* should receive each
supplier's allocated dollars is a business fact, not something to guess —
same lesson as the Bon Secours fee-formula mistake earlier this project.
That needs Brandi's confirmation per supplier before seeding. Also, several
suppliers on the original "Tier C" candidate list (Airgas, CME, WellLink)
turned out on inspection to have facility-level detail sheets after all —
they may only need Tier A/B column-map onboarding, not this pipeline;
re-triage needed. `db/schema_mssql.sql` is now kept in sync with
`schema.sql` (mirrored in the same pass) — the two must never be allowed
to diverge; any future schema change goes into both files together.

## Streamlit UI Check (historical: the Streamlit UI has been removed)

Checked whether the UI alone (no scripts) can onboard a new supplier and
safely process/export a job, especially for Tier C.

**Fixed:**
- Admin → Suppliers form was missing `header_row`, `max_read_columns`,
  `job_type`, and `requires_manual_confirmation` — real `supplier_profile`
  columns the engine already used (e.g. CME needs `header_row=1`, Carolon
  needs `max_read_columns=22`) but that had no UI field at all. Added.
- No exceptions/warnings were visible anywhere in the UI — a `needs_review`
  job could be downloaded from Export with zero indication of *why* it
  needed review. Added an exceptions panel to the Export page (reads the
  `exception` table for the selected job, auto-expanded when the job is
  `needs_review`) — this matters most for Tier C, where a warning can mean
  an extracted total or allocation wasn't fully verified.
- Verified (standalone, outside the Streamlit runtime, which is broken in
  this dev environment — see below) that the exact SQL/logic added runs
  correctly against `init_db()`: the new supplier_profile columns insert
  and read back correctly, and the `exception` table query used by the new
  Export panel runs without error.

**Not fixed / still a gap:**
- There is still no UI editor for `supplier_extraction_rule` /
  `supplier_allocation_rule` (Tier C config) — those still have to be
  seeded via a script, the same way every supplier onboarded so far
  (Guerbet, Viscot, Zier, Bon Secours, Harbinger, Propio, Electro Medical,
  Medegen, Carolon, CME) was onboarded — via a seed script, not the Admin
  form. Building a full rule editor (5 extraction methods x 3 allocation
  types, with per-method fields) is a bigger UI project; flagging rather
  than rushing it.
- Could not actually launch `streamlit run ui/app.py` in this environment —
  the installed `streamlit` package is broken (`ModuleNotFoundError:
  streamlit.proto`), unrelated to this change. Also has no way to see
  rendered UI (no browser tool). Changes were verified by syntax check +
  standalone SQL/logic tests only, not by viewing the rendered pages —
  reinstall/verify `streamlit` locally before trusting the UI renders as
  described.

## Known Issues / Future Work

### Immediate
- [ ] Bon Secours: alias/review-queue triage to close the ~14% unmatched-dollar gap (see above) — fee formula itself is confirmed and implemented
- [ ] Electro Medical match rate needs review-queue triage / threshold tuning
- [ ] The two recurring Guerbet unmatched customers (JDE 854488, 766089) — fixed via `seed_guerbet.py` known-alias linking (now resolves by entity code instead of a broken heuristic); a 3rd/4th customer (PEC 825384, TX0238) still needs manual review per month
- [ ] Payment ID column-based resolution (for suppliers that include it in the file) is implemented but untested
- [ ] Onboard a real Tier C supplier (extraction + allocation rules) once Brandi confirms allocation targets — Komet is the leading candidate (extraction already verified against a real file)
- [ ] Re-triage Airgas / CME / WellLink — they have facility-level detail sheets, may belong in Tier A/B instead of Tier C
- [x] `db/schema_mssql.sql` mirrored to match `schema.sql` (Tier C tables/columns, plus a pre-existing `max_read_columns` gap found while doing so) — keep both in sync on every future schema change, never let them diverge

### Near-term
- [ ] Carolon needs its own onboarding pass — its raw "Contract ID" column is actually a facility code, not the real Salesforce Contract ID, so a straight column-map won't work
- [ ] Batch processing: watch a folder and auto-process new files
- [x] Medline support: GPO ID verified against a key file, item-level rows rolled up per GPO ID per month (key file, Contract ID and real headers still to come; see `engine/supplier_presets.py` TODOs)

### Longer-term
- [ ] Azure SQL migration (schema is compatible)
- [ ] Azure Blob Storage for file storage (vs. local temp files)
- [ ] Teams integration: auto-detect new files in Alliant Receipts channel
- [ ] Direct Salesforce upload via API (vs. manual paste)
