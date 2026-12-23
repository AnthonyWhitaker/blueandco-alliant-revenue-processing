"""
Client spreadsheet layouts that are not a plain header-plus-rows sheet, run through the real
pipeline on the fake samples of scripts/make_layout_samples.py:
  - a report with title rows above the table, totals below it and a stated fee percentage
  - a wide item-level detail sheet with wrapped headers
  - bank deposit exports (one ACH credit per CSV; "Transaction Search Results" with two rows
    per deposit), uploaded for a lump-sum supplier
"""

from datetime import date

import pytest

from core import column_maps, jobs, reviews, suppliers, tier_c
from core.errors import ColumnChoiceRequiredError
from engine.file_reader import find_header_row, read_supplier_file
from engine.member_loader import create_member
from models.column_maps import ColumnMappingInput
from models.reviews import ReviewApproval
from models.suppliers import SupplierInput
from models.tier_c import AllocationRuleInput, ExtractionRuleInput
from scripts import make_layout_samples as samples

REPORT_MAP = {"Customer ID": "jde_number", "Name": "customer_name", "Extension": "sales_amount"}
WIDE_MAP = {
    "CUSTOMER NAME": "customer_name", "ADDRESS": "address", "CITY": "city", "ST": "state", "ZIP": "zip",
    "GPO ID": "entity_code_hint", "CUSTOMER NUMBER": "jde_number", "SALES": "sales_amount",
    "ADMIN FEE": "fee_amount", "INVOICE DATE": "process_date",
}


@pytest.fixture(autouse=True)
def _dirs(tmp_path, monkeypatch):
    monkeypatch.setenv("REVENUE_UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setenv("REVENUE_OUTPUT_DIR", str(tmp_path / "outputs"))


@pytest.fixture
def files(tmp_path):
    return samples.write_all(tmp_path / "samples")


@pytest.fixture
def members(conn):
    return {
        "ems": create_member(conn, "City of Maplewood EMS", premier_entity_code="EC700", city="Maplewood",
                             state="FL", zip_code="33000"),
        "prairie": create_member(conn, "Prairie Wind Pain Clinic", premier_entity_code="EC701", city="Elk Grove",
                                 state="OK", zip_code="73000"),
        "juniper": create_member(conn, "Juniper Family Practice", premier_entity_code="EC702", city="Red Mesa",
                                 state="NM", zip_code="87000"),
    }


def _supplier(conn, name, mapping=None, **settings):
    supplier = suppliers.create_supplier(conn, SupplierInput(name=name, **settings))
    for source, canonical in (mapping or {}).items():
        column_maps.save_mapping(conn, supplier.id, ColumnMappingInput(source_column=source, canonical_field=canonical))
    return supplier.id


def _run(conn, supplier_id, path, timeframe="3Q26", name=None):
    job = jobs.create_job(conn, supplier_id, [(name or path.name, path.read_bytes())], date(2026, 10, 29),
                          timeframe=timeframe)
    return jobs.run_job(conn, job.id)


def _messages(conn, job_id):
    return [e.message for e in jobs.list_exceptions(conn, job_id)]


# --- report with title rows -------------------------------------------------------

def test_report_header_is_found_below_the_titles(conn, files, members):
    """Header on row 10, supplier left at the default header row: the table is still read."""
    sid = _supplier(conn, "Lakeshore Fire Supply", REPORT_MAP, fee_rate=0.03, skip_rows_where_col_null="Customer ID")
    job = _run(conn, sid, files[samples.REPORT_NAME])
    assert (job.status, job.row_count) == ("needs_review", 1)      # a name-only file: the customer goes to review
    assert any("Column headers found on row 10" in m for m in _messages(conn, job.id))
    # The 'Total:', fee % and fee due lines under the table are left out, not read as customers.
    assert job.reconciliation.input.dropped_rows == 3

    item = reviews.list_pending_items(conn, job.id)[0]
    assert (item.customer_name_sample, item.jde_number) == ("City of Maplewood EMS", "79001EMS")
    result = reviews.approve(conn, item.id, ReviewApproval(member_id=members["ems"]))
    assert result.job.status == "completed"
    (row,) = jobs.get_preview(conn, job.id).upload
    # Fee = Extension x the supplier's 3% rate; no dates in the file, so the quarter's first month.
    assert (row.pec, row.volume, row.total_revenue, row.earned_period) == ("EC700", 6059.37, 181.78, date(2026, 7, 1))

    # Next quarter the same customer ID matches without review, wherever the table starts.
    again = _run(conn, sid, files[samples.REPORT_NAME], timeframe="4Q26")
    assert again.status == "completed" and again.total_revenue == pytest.approx(181.78, abs=0.005)


def test_report_with_several_customers_and_a_configured_header_row(conn, tmp_path, members):
    path = tmp_path / "report.xlsx"
    samples.write_report(path, [("79001EMS", "City of Maplewood EMS", 1000.0), ("79002FD", "Juniper Fire Dept", 250.5)])
    sid = _supplier(conn, "Lakeshore Fire Supply", REPORT_MAP, fee_rate=0.03, header_row=9,
                    skip_rows_where_col_null="Customer ID")
    job = _run(conn, sid, path)
    assert job.row_count == 2 and job.reconciliation.input.revenue == pytest.approx(37.515)
    assert not any("Column headers found" in m for m in _messages(conn, job.id))    # the setting was right


def test_report_without_a_fee_rate_says_what_to_set(conn, files, members):
    sid = _supplier(conn, "Lakeshore Fire Supply", REPORT_MAP)
    # At upload: stopped, with the fee as the one thing the file has no column for.
    with pytest.raises(ColumnChoiceRequiredError) as raised:
        _run(conn, sid, files[samples.REPORT_NAME])
    (choice,) = raised.value.files
    assert choice["missing"] == [["fee_amount"]] and choice["found"]["sales_amount"] == "Extension"
    # When read (a job uploaded before the supplier's settings changed):
    profile = dict(conn.execute("SELECT * FROM supplier_profile WHERE id = ?", (sid,)).fetchone())
    with pytest.raises(ValueError, match="Set the supplier's fee rate"):
        read_supplier_file(str(files[samples.REPORT_NAME]), profile, conn)


def test_one_matching_cell_does_not_move_the_header_row():
    col_map = {"name": "customer_name", "amount": "fee_amount", "city": "city"}
    rows = [["Name", "Fee"], ["Acme", 1.0], ["Name", "Amount", "City"]]
    assert find_header_row(rows, 0, col_map, []) == 2
    assert find_header_row([["Report"], ["Name"], ["Acme"]], 0, col_map, []) == 0
    assert find_header_row(rows, 2, col_map, []) == 2
    assert find_header_row([], 3, col_map, []) == 3


def test_column_map_suggestions_find_the_header_row(conn, files):
    sid = _supplier(conn, "Brightwell Labs")
    report = {m.source_column: m.canonical_field
              for m in column_maps.infer_from_sample(conn, sid, str(files[samples.REPORT_NAME]))}
    assert report == REPORT_MAP
    wide = {" ".join(m.source_column.split()): m.canonical_field
            for m in column_maps.infer_from_sample(conn, sid, str(files[samples.WIDE_NAME]))}
    assert {k: wide[k] for k in WIDE_MAP} == WIDE_MAP              # including ST -> state


# --- wide item-level detail -------------------------------------------------------

def test_wide_detail_rolls_up_by_facility_and_month(conn, files, members):
    sid = _supplier(conn, "Brightwell Labs", WIDE_MAP)
    job = _run(conn, sid, files[samples.WIDE_NAME], timeframe="1Q26")
    assert (job.status, job.row_count, job.total_revenue, job.total_volume) == ("completed", 3, 11.43, 381.0)
    rows = {(r.pec, r.earned_period): (r.volume, r.total_revenue) for r in jobs.get_preview(conn, job.id).upload}
    assert rows == {("EC701", date(2026, 1, 1)): (254.0, 7.62), ("EC702", date(2026, 2, 1)): (127.0, 3.81)}


# --- bank deposit files, uploaded for a lump-sum supplier ---------------------------------

def _bank_supplier(conn, name, payor, member_id):
    sid = _supplier(conn, name, job_type="pivot_allocation", requires_manual_confirmation=True)
    tier_c.save_extraction_rule(conn, sid, ExtractionRuleInput(
        extraction_method="header_column_sum", rule_name="Deposit", label_text="Amount", row_filter_text=payor,
    ))
    tier_c.save_allocation_rule(conn, sid, AllocationRuleInput(
        allocation_type="percent", extraction_rule_name="Deposit", member_id=member_id, allocation_value=100,
    ))
    return sid


def test_bank_csv_deposit_is_allocated_to_the_suppliers_facility(conn, files, members):
    sid = _bank_supplier(conn, "Northwind Dental", "northwind dental", members["prairie"])
    job = _run(conn, sid, files[samples.BANK_CSV_NAME], timeframe="4Q26")
    assert (job.status, job.total_revenue) == ("needs_review", 344.36)       # always signed off by a person
    (row,) = jobs.get_preview(conn, job.id).upload
    assert (row.pec, row.total_revenue, row.pmt_for_time_frame) == ("EC701", 344.36, "4Q26")


def test_bank_search_results_only_the_suppliers_deposits_count(conn, files, members):
    """Three payors in one file, two rows per deposit (values, then the description naming the payor)."""
    path = files[samples.BANK_SEARCH_NAME]
    northwind = _bank_supplier(conn, "Northwind Dental", "NORTHWIND DENTAL", members["prairie"])
    cedarloom = _bank_supplier(conn, "Cedarloom", "Comp Name: CEDARLOOM COMPANY", members["juniper"])
    assert _run(conn, northwind, path).total_revenue == 6749.51
    job = _run(conn, cedarloom, path)
    assert [(r.pec, r.total_revenue) for r in jobs.get_preview(conn, job.id).upload] == [("EC702", 882.87)]


def test_bank_file_that_does_not_mention_the_supplier_books_nothing(conn, files, members):
    sid = _bank_supplier(conn, "Someone Else", "ZENITH OPTICAL", members["ems"])
    job = _run(conn, sid, files[samples.BANK_SEARCH_NAME])
    assert job.status == "needs_review" and not job.total_revenue
    assert jobs.get_preview(conn, job.id).upload == []
    assert any("mention 'ZENITH OPTICAL'" in m and "nothing in this file is for this supplier" in m
               for m in _messages(conn, job.id))


def test_header_column_sum_without_a_filter_adds_every_deposit(conn, files, members):
    sid = _supplier(conn, "All Deposits", job_type="pivot_allocation")
    tier_c.save_extraction_rule(conn, sid, ExtractionRuleInput(
        extraction_method="header_column_sum", rule_name="Deposit", label_text="amount"))
    tier_c.save_allocation_rule(conn, sid, AllocationRuleInput(
        allocation_type="remainder", extraction_rule_name="Deposit", member_id=members["ems"]))
    assert _run(conn, sid, files[samples.BANK_SEARCH_NAME]).total_revenue == 7682.04


def test_header_column_sum_needs_its_header(conn, files, members):
    with pytest.raises(ValueError, match="Column Header is required"):
        ExtractionRuleInput(extraction_method="header_column_sum", rule_name="Deposit")
    sid = _supplier(conn, "Wrong Header", job_type="pivot_allocation")
    tier_c.save_extraction_rule(conn, sid, ExtractionRuleInput(
        extraction_method="header_column_sum", rule_name="Deposit", label_text="Deposit Total"))
    tier_c.save_allocation_rule(conn, sid, AllocationRuleInput(
        allocation_type="remainder", extraction_rule_name="Deposit", member_id=members["ems"]))
    job = _run(conn, sid, files[samples.BANK_CSV_NAME])
    assert any("No column headed 'Deposit Total'" in m for m in _messages(conn, job.id))
