"""
Create a fresh SQLite database with synthetic data for the Playwright suite
(frontend/e2e), plus the sample supplier file the tests upload.

    REVENUE_DB_PATH=/tmp/e2e/revenue.db python scripts/seed_e2e.py /tmp/e2e

Synthetic only (tests/fixtures.py): no real member or supplier data.
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import column_maps, suppliers, tier_c  # noqa: E402
from engine.db import init_db  # noqa: E402
from engine.member_loader import create_member  # noqa: E402
from models.column_maps import ColumnMappingInput  # noqa: E402
from models.suppliers import SupplierInput  # noqa: E402
from scripts import make_layout_samples  # noqa: E402
from models.tier_c import AllocationRuleInput, ExtractionRuleInput  # noqa: E402
from tests.fixtures import COLUMN_MAP, FILE_NAME, make_members, make_supplier, write_supplier_file  # noqa: E402

out = Path(sys.argv[1])
out.mkdir(parents=True, exist_ok=True)

conn = init_db()
make_supplier(conn, column_map=COLUMN_MAP)
members = make_members(conn)
# Lets the Acme file's Payment ID resolve from the ledger (payor, date, amount).
conn.execute(
    "INSERT INTO payment_ledger (payor, payment_received_date, deposit_amount, sf_payment_id) VALUES (?, ?, ?, ?)",
    ("Acme Supply", "2025-07-02", 300.00, "PAY-ACME-1"),
)
conn.commit()

pivot = make_supplier(conn, name="Pivot Demo", job_type="pivot_allocation")
tier_c.save_extraction_rule(conn, pivot, ExtractionRuleInput(
    extraction_method="named_cell", rule_name="Gross", sheet_name="Summary", cell_address="E8",
    is_sales_amount=True, sort_order=1,
))
tier_c.save_extraction_rule(conn, pivot, ExtractionRuleInput(
    extraction_method="label_lookup", rule_name="Fees Withheld", label_text="Fees",
    value_row_offset=0, value_col_offset=1, sort_order=2,
))
tier_c.save_allocation_rule(conn, pivot, AllocationRuleInput(
    extraction_rule_name="Gross", member_id=members["general"], allocation_type="percent", allocation_value=60,
))

# Layouts that are not a plain header-plus-rows sheet (scripts/make_layout_samples.py, all fake):
# a bank deposit supplier whose rule the test finishes in the Admin form, and a report-style sheet.
layout_files = make_layout_samples.write_all(out)
prairie = create_member(conn, "Prairie Wind Pain Clinic", premier_entity_code="EC701", city="Elk Grove",
                        state="OK", zip_code="73000")
create_member(conn, "City of Maplewood EMS", premier_entity_code="EC700", city="Maplewood", state="FL",
              zip_code="33000")
bank = suppliers.create_supplier(conn, SupplierInput(
    name="Northwind Dental", job_type="pivot_allocation", requires_manual_confirmation=True)).id
tier_c.save_extraction_rule(conn, bank, ExtractionRuleInput(
    extraction_method="header_column_sum", rule_name="Deposit", label_text="Amount"))
tier_c.save_allocation_rule(conn, bank, AllocationRuleInput(
    extraction_rule_name="Deposit", member_id=prairie, allocation_type="percent", allocation_value=100))
report = suppliers.create_supplier(conn, SupplierInput(
    name="Lakeshore Fire Supply", fee_rate=0.03, skip_rows_where_col_null="Customer ID")).id
for source, canonical in (("Customer ID", "jde_number"), ("Name", "customer_name"), ("Extension", "sales_amount")):
    column_maps.save_mapping(conn, report, ColumnMappingInput(source_column=source, canonical_field=canonical))

write_supplier_file(out / FILE_NAME)
print(f"seeded {out}")
