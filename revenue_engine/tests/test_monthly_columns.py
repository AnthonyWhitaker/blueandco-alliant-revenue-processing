"""
Files that carry an amount as one column per month ("monthly:" column map rules): each file row
becomes one row per month, earned in that month. The layout is modelled on Labcorp's quarterly
report (title block, totals above the headers, wrapped headers); every name and amount is made up.
"""

from datetime import date

import openpyxl
import pytest

from core import column_maps, jobs
from core.errors import InvalidInputError
from engine.file_reader import check_columns, read_supplier_file_detailed
from engine.member_loader import create_member
from engine.normalizer import parse_month_from_header
from engine.supplier_presets import add_missing_suppliers
from models.column_maps import ColumnMappingInput

from .conftest import make_supplier

HEADER = ["labcorp Acct Number", "labcorp Account Name", "GPO\nMember\nNumber", "Report City", "Report\nSt",
          "Apr-26 CM\nCollected\nRevenue:", "May-26 CM\nCollected\nRevenue:", "Jun-26 CM\nCollected\nRevenue:",
          "2Q 2026 Total\nRevenue"]
ROWS = [
    # account, name, GPO number, city, state, April, May, June, quarter total
    ("10000001", "Example General Hospital", "900001", "SPRINGFIELD", "IL", 100.0, 200.0, 700.0, 1000.0),
    ("10000002", "Example Gen Hosp Micro*I", "900001", "SPRINGFIELD", "IL", 0.0, 500.0, 1500.0, 2000.0),
    ("20000001", "Sample County Hospital", "900002", "RIVERTON", "KY", 3000.0, 0.0, 4011.97, 7011.97),
    ("20000002", "Sample County Clinic", "900002", "RIVERTON", "KY", -4.98, -6.99, 0.0, -11.97),
    ("30000001", "Third Example Clinic", "900003", "LAKEVIEW", "TX", 0.0, None, 0.0, 0.0),      # nothing this quarter
]
TOTAL = sum(r[-1] for r in ROWS)            # 10,000.00 of revenue: a 300.00 fee at 3%
FILE_NAME = "Labcorp 2026.07.20 300.00 Ledger.xlsx"


@pytest.fixture(autouse=True)
def _dirs(tmp_path, monkeypatch):
    monkeypatch.setenv("REVENUE_UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setenv("REVENUE_OUTPUT_DIR", str(tmp_path / "outputs"))


@pytest.fixture
def labcorp(conn):
    """The built-in Labcorp supplier, and the three facilities the made-up file names."""
    add_missing_suppliers(conn)
    create_member(conn, "Example General Hospital", premier_entity_code="900001", city="Springfield", state="IL",
                  zip_code="62701")
    create_member(conn, "Sample County Hospital", premier_entity_code="900002", city="Riverton", state="KY",
                  zip_code="40000")
    create_member(conn, "Third Example Clinic", premier_entity_code="900003", city="Lakeview", state="TX",
                  zip_code="75000")
    return conn.execute("SELECT id FROM supplier_profile WHERE name = 'Labcorp'").fetchone()["id"]


def report(tmp_path, rows=ROWS, header=HEADER, extra=(), name="f.xlsx") -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "2Q26 Alliant Purchasing"
    total = sum(r[-1] for r in rows)
    ws.append([None, None, None, "2Q 2026 Total Revenue:", None, None, None, None, total])
    ws.append([None, None, None, "3% Admin. Fee due:", None, None, None, None, round(total * 0.03, 2)])
    ws.append([None, None, None, "Payment Info Number: 0000000000"])
    ws.append(["Alliant Purchasing, LLC."])
    ws.append([None, None, None, None, None, *[sum(r[i] or 0 for r in rows) for i in (5, 6, 7)], total])
    ws.append(header)
    for row in [*rows, *extra]:
        ws.append(list(row))
    wb.save(tmp_path / name)
    return (tmp_path / name).read_bytes()


def _profile(conn, supplier_id):
    return dict(conn.execute("SELECT * FROM supplier_profile WHERE id = ?", (supplier_id,)).fetchone())


def _messages(conn, job_id):
    return [e.message for e in jobs.list_exceptions(conn, job_id)]


def _run(conn, supplier_id, content, name=FILE_NAME):
    job = jobs.create_job(conn, supplier_id, [(name, content)], date(2026, 7, 20), timeframe="2Q26")
    return jobs.run_job(conn, job.id)


# --- the month in a header -------------------------------------------------------------

@pytest.mark.parametrize("header, month", [
    ("Apr-26 CM\nCollected\nRevenue:", "2026-04-01"),
    ("Sales May 2026", "2026-05-01"),
    ("Sept. '25 sales", "2025-09-01"),
    ("Fee through Dec 31 2025", "2025-12-01"),
    ("2026-06 Fee", "2026-06-01"),
    ("2026-04-01 00:00:00", "2026-04-01"),          # a date cell as a header
    ("04/2026", "2026-04-01"),
    ("2Q 2026 Total Revenue", None),
    ("Market 26", None),                             # not the month of March
    ("12/31/2026", None),
    ("Report St", None),
])
def test_the_month_a_header_names(header, month):
    assert parse_month_from_header(header) == month


# --- through a job ---------------------------------------------------------------------

def test_the_quarterly_report_becomes_one_row_per_facility_per_month(conn, labcorp, tmp_path):
    job = _run(conn, labcorp, report(tmp_path))
    assert job.status == "completed" and (job.matched_count, job.unmatched_count) == (15, 0)
    assert job.total_revenue == pytest.approx(300.0) and job.reconciliation.balanced

    upload = sorted((r.pec, str(r.earned_period), round(r.volume, 2), round(r.total_revenue, 2), r.pmt_for_time_frame)
                    for r in jobs.get_preview(conn, job.id).upload)
    assert upload == [
        ("900001", "2026-04-01", 100.0, 3.0, "2Q26"),
        ("900001", "2026-05-01", 700.0, 21.0, "2Q26"),
        ("900001", "2026-06-01", 2200.0, 66.0, "2Q26"),
        ("900002", "2026-04-01", 2995.02, 89.85, "2Q26"),       # 3,000.00 less the 4.98 credit
        ("900002", "2026-05-01", -6.99, -0.21, "2Q26"),         # a month with only a credit
        ("900002", "2026-06-01", 4011.97, 120.36, "2Q26"),
        # A month with no revenue is a 0.00 row, as when every row is copied once per month by hand.
        ("900003", "2026-04-01", 0.0, 0.0, "2Q26"),
        ("900003", "2026-05-01", 0.0, 0.0, "2Q26"),
        ("900003", "2026-06-01", 0.0, 0.0, "2Q26"),
    ]
    messages = _messages(conn, job.id)
    assert any("Split into one row per month (Apr 2026, May 2026, Jun 2026) from the file's monthly columns: "
               "5 file row(s) became 15." in m for m in messages)
    assert not any("left out of the input" in m for m in messages)
    # Every row has its month: nothing falls back to the first month of the timeframe.
    assert not any("no usable date" in m for m in messages)
    assert not any("Unmapped columns" in m and "Collected" in m for m in messages)


def test_a_total_row_under_the_table_is_set_aside_before_the_split(conn, labcorp, tmp_path):
    total_row = [None, None, None, None, None, *[sum(r[i] or 0 for r in ROWS) for i in (5, 6, 7)], TOTAL]
    result = read_supplier_file_detailed(
        _save(tmp_path, report(tmp_path, extra=[total_row])), _profile(conn, labcorp), conn)
    assert len(result.df) == 15 and result.df["sales_amount"].sum() == pytest.approx(TOTAL)
    assert list(result.dropped["__drop_reason"]) == ["blank 'labcorp Account Name'"]


def test_months_that_do_not_add_up_to_the_total_column_are_reported(conn, labcorp, tmp_path):
    rows = [ROWS[0][:8] + (1500.0,), *ROWS[1:]]          # the first row's total says 1,500.00, its months 1,000.00
    result = read_supplier_file_detailed(_save(tmp_path, report(tmp_path, rows)), _profile(conn, labcorp), conn)
    assert any("On 1 row(s) the monthly columns don't add up to '2Q 2026 Total\nRevenue' (by up to 500.00, on "
               "sheet row 7). The monthly amounts were used." in w for w in result.warnings)
    assert result.df["sales_amount"].sum() == pytest.approx(TOTAL)


def test_a_report_without_monthly_columns_still_reads_by_the_quarter(conn, labcorp, tmp_path):
    header = HEADER[:5] + ["2Q 2026 Total\nRevenue"]
    rows = [r[:5] + (r[8],) for r in ROWS]
    wb = openpyxl.Workbook()
    for _ in range(5):
        wb.active.append(["Title"])
    wb.active.append(header)
    for row in rows:
        wb.active.append(list(row))
    wb.save(tmp_path / "q.xlsx")
    result = read_supplier_file_detailed(str(tmp_path / "q.xlsx"), _profile(conn, labcorp), conn)
    assert len(result.df) == 5 and "process_date" not in result.df.columns
    assert not any("Split into one row per month" in w for w in result.warnings)


# --- the rule on its own -----------------------------------------------------------------

def _save(tmp_path, content, name="read.xlsx") -> str:
    (tmp_path / name).write_bytes(content)
    return str(tmp_path / name)


def _table(tmp_path, header, rows, name="t.xlsx") -> str:
    wb = openpyxl.Workbook()
    wb.active.append(header)
    for row in rows:
        wb.active.append(list(row))
    wb.save(tmp_path / name)
    return str(tmp_path / name)


def test_monthly_fee_columns_without_a_total_column(conn, tmp_path):
    supplier = make_supplier(conn, name="Monthly Co", column_map={"Facility": "customer_name",
                                                                  "monthly:Admin Fee": "fee_amount"})
    path = _table(tmp_path, ["Facility", "Admin Fee Jan 2026", "Admin Fee Feb 2026", "Notes"], [
        ("General Hospital", 10.0, 20.0, "a"),
        ("Mercy Medical Center", None, 5.5, "b"),
        (None, 10.0, 25.5, None),                          # the total row: set aside, never split
    ])
    profile = _profile(conn, supplier)
    check = check_columns(path, profile, conn)
    assert check.missing == [] and check.found["fee_amount"] == "Admin Fee Jan 2026"

    result = read_supplier_file_detailed(path, profile, conn)
    assert [(r["customer_name"], r["process_date"], r["fee_amount"]) for r in result.df.to_dict("records")] == [
        ("General Hospital", "2026-01-01", 10.0), ("General Hospital", "2026-02-01", 20.0),
        ("Mercy Medical Center", "2026-01-01", 0.0), ("Mercy Medical Center", "2026-02-01", 5.5),
    ]
    assert len(result.dropped) == 1 and any("Unmapped columns (will be ignored): ['Notes']" in w for w in result.warnings)


def test_one_amount_by_month_and_the_other_in_one_column_cannot_be_split(conn, tmp_path):
    supplier = make_supplier(conn, name="Monthly Co", column_map={
        "Facility": "customer_name", "monthly:Sales": "sales_amount", "Admin Fee": "fee_amount"})
    path = _table(tmp_path, ["Facility", "Sales Jan 2026", "Sales Feb 2026", "Admin Fee"],
                  [("General Hospital", 100.0, 200.0, 9.0)])
    with pytest.raises(ValueError, match="sales_amount in one column per month but fee_amount in a single column"):
        read_supplier_file_detailed(path, _profile(conn, supplier), conn)


def test_a_monthly_rule_only_fills_an_amount(conn):
    supplier = make_supplier(conn, name="Monthly Co")
    with pytest.raises(InvalidInputError, match="can only fill sales_amount or fee_amount"):
        column_maps.save_mapping(conn, supplier, ColumnMappingInput(source_column="monthly:Name",
                                                                    canonical_field="customer_name"))
    saved = column_maps.save_mapping(conn, supplier, ColumnMappingInput(source_column="monthly:Collected Revenue",
                                                                        canonical_field="sales_amount"))
    assert saved.source_column == "monthly:Collected Revenue"
