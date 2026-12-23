"""
Files whose headers the supplier's column map doesn't cover: the upload is stopped so the user can
match the file's columns (core.jobs.create_job `columns`) instead of becoming a job that fails, and
a fee read through a column matched that way is held against the deposit before it is processed.
All data here is made up; the header sets are modelled on real layout changes.
"""

from datetime import date

import openpyxl
import pytest
from fastapi.testclient import TestClient

from api.main import create_app
from core import column_maps, jobs
from core.errors import ColumnChoiceRequiredError, FeeTotalConfirmationError, InvalidInputError
from engine.file_reader import check_columns, read_supplier_file

from .conftest import make_members, make_supplier

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
RECEIVED = date(2026, 12, 3)

# A supplier whose fee column was renamed: the map reads "Fee Share", the file now says "Shareback Amount".
SHARE_MAP = {
    "Facility Entity Code": "entity_code_hint", "Facility Name": "customer_name", "State": "state",
    "Earned Period": "process_date", "Sales": "sales_amount", "Fee Share": "fee_amount",
}
SHARE_HEADER = ["Parent Name", "Facility Entity Code", "Facility Name", "State", "Earned Period",
                "Fee Share %", "Sales", "Admin Fee", "Shareback Amount"]
SHARE_ROWS = [
    ["Group", "EC100", "General Hospital", "TX", "2026-10-01", 0.5, 1000.0, 30.0, 15.0],
    ["Group", "EC200", "Mercy Medical Center", "TX", "2026-10-01", 0.5, 2000.0, 60.0, 30.0],
]
SHARE_FILE = "Share Health 2026.12.03 45.00 Ledger.xlsx"       # the deposit is the Shareback total

# An order export with nothing the supplier's (template) map reads, under two title rows.
TEMPLATE_MAP = {"Premier Entity Code": "entity_code_hint", "Total Revenue": "fee_amount", "Volume": "sales_amount"}
ORDER_TITLES = [["Order detail report"], ["Run date", "2026-11-16"]]
ORDER_HEADER = ["Order Number", "Customer Name", "Customer Facility", "Order Date", "Net Amount", "Rebate"]
ORDER_ROWS = [[5001, "Pat Example", "General Hospital", "2026-10-03", 200.0, 6.0],
              [5002, "Sam Sample", "Mercy Medical Center", "2026-10-09", 100.0, 3.0]]


@pytest.fixture(autouse=True)
def _dirs(tmp_path, monkeypatch):
    monkeypatch.setenv("REVENUE_UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setenv("REVENUE_OUTPUT_DIR", str(tmp_path / "outputs"))


@pytest.fixture
def sid(conn):
    make_members(conn)
    return make_supplier(conn, name="Share Health", column_map=SHARE_MAP)


def content(tmp_path, rows, name="f.xlsx") -> bytes:
    wb = openpyxl.Workbook()
    for row in rows:
        wb.active.append(row)
    wb.save(tmp_path / name)
    return (tmp_path / name).read_bytes()


def share_file(tmp_path, extra_rows=()) -> bytes:
    return content(tmp_path, [SHARE_HEADER, *SHARE_ROWS, *extra_rows])


def _stored(tmp_path):
    folder = tmp_path / "uploads"
    return list(folder.iterdir()) if folder.exists() else []


def _messages(conn, job_id):
    return [e.message for e in jobs.list_exceptions(conn, job_id)]


def _map(conn, supplier_id):
    return {m.source_column: m.canonical_field for m in column_maps.list_mappings(conn, supplier_id)}


# --- a renamed fee column ------------------------------------------------------------

def test_a_file_without_the_fee_column_asks_instead_of_failing(conn, sid, tmp_path):
    with pytest.raises(ColumnChoiceRequiredError) as raised:
        jobs.create_job(conn, sid, [(SHARE_FILE, share_file(tmp_path))], RECEIVED)
    (choice,) = raised.value.files
    assert choice["file_name"] == SHARE_FILE and choice["headers"] == SHARE_HEADER
    assert choice["missing"] == [["fee_amount"]]
    assert choice["found"] == {"entity_code_hint": "Facility Entity Code", "customer_name": "Facility Name",
                               "state": "State", "process_date": "Earned Period", "sales_amount": "Sales"}
    assert choice["expected"]["fee_amount"] == ["Fee Share"]
    assert "has no column that Share Health's column map reads the fee amount from" in raised.value.message
    # No job, and nothing kept of the upload.
    assert jobs.list_jobs(conn) == [] and _stored(tmp_path) == []


def test_the_matched_column_is_read_for_this_job_only(conn, sid, tmp_path):
    picked = {SHARE_FILE: {"fee_amount": "Shareback Amount"}}
    job = jobs.create_job(conn, sid, [(SHARE_FILE, share_file(tmp_path))], RECEIVED, columns=picked)
    job = jobs.run_job(conn, job.id)
    assert job.status != "failed" and job.reconciliation.input.revenue == pytest.approx(45.0)
    assert "Column 'Shareback Amount' read as fee_amount, matched at upload." in _messages(conn, job.id)
    # The supplier's column map is as it was, so the next file asks again.
    assert "Shareback Amount" not in _map(conn, sid)
    with pytest.raises(ColumnChoiceRequiredError):
        jobs.create_job(conn, sid, [(SHARE_FILE, share_file(tmp_path))], RECEIVED)


def test_remembered_columns_join_the_suppliers_column_map(conn, sid, tmp_path):
    picked = {SHARE_FILE: {"fee_amount": "Shareback Amount"}}
    jobs.create_job(conn, sid, [(SHARE_FILE, share_file(tmp_path))], RECEIVED, columns=picked, remember_columns=True)
    assert _map(conn, sid)["Shareback Amount"] == "fee_amount" and _map(conn, sid)["Fee Share"] == "fee_amount"
    job = jobs.create_job(conn, sid, [(SHARE_FILE, share_file(tmp_path))], RECEIVED)     # nothing to match now
    assert jobs.run_job(conn, job.id).reconciliation.input.revenue == pytest.approx(45.0)


# --- the fee total against the deposit -----------------------------------------------

def test_a_fee_total_that_is_not_the_deposit_has_to_be_confirmed(conn, sid, tmp_path):
    # "Admin Fee" is the fee before the share: twice the deposit.
    picked = {SHARE_FILE: {"fee_amount": "Admin Fee"}}
    files = [(SHARE_FILE, share_file(tmp_path))]
    with pytest.raises(FeeTotalConfirmationError) as raised:
        jobs.create_job(conn, sid, files, RECEIVED, columns=picked)
    assert raised.value.check == {"fee_total": 90.0, "deposit_amount": 45.0, "row_count": 2, "unreadable_amounts": 0}
    assert "adds up to $90.00 over 2 row(s), but the deposit in the file name is $45.00" in raised.value.message
    assert jobs.list_jobs(conn) == [] and _stored(tmp_path) == []

    # Confirming another total (the column was changed since) is not a confirmation.
    with pytest.raises(FeeTotalConfirmationError):
        jobs.create_job(conn, sid, files, RECEIVED, columns=picked, confirmed_fee_total=45.0)
    job = jobs.create_job(conn, sid, files, RECEIVED, columns=picked, confirmed_fee_total=90.0)
    assert jobs.run_job(conn, job.id).reconciliation.input.revenue == pytest.approx(90.0)


def test_a_total_row_is_not_counted_in_the_fee_total(conn, sid, tmp_path):
    total_row = [None, None, None, None, None, None, 3000.0, 90.0, 45.0]
    files = [(SHARE_FILE, share_file(tmp_path, [total_row]))]
    job = jobs.create_job(conn, sid, files, RECEIVED, columns={SHARE_FILE: {"fee_amount": "Shareback Amount"}})
    assert job.status == "uploaded"       # 45.00, not 90.00: no confirmation asked


def test_a_file_name_without_a_deposit_has_nothing_to_compare_with(conn, sid, tmp_path):
    files = [("October.xlsx", share_file(tmp_path))]
    picked = {"October.xlsx": {"fee_amount": "Shareback Amount"}}
    with pytest.raises(FeeTotalConfirmationError) as raised:
        jobs.create_job(conn, sid, files, RECEIVED, columns=picked)
    assert raised.value.check["deposit_amount"] is None and raised.value.check["fee_total"] == 45.0
    assert jobs.create_job(conn, sid, files, RECEIVED, columns=picked, confirmed_fee_total=45.0).status == "uploaded"


def test_a_column_that_holds_no_amounts_says_so(conn, sid, tmp_path):
    with pytest.raises(FeeTotalConfirmationError) as raised:
        jobs.create_job(conn, sid, [(SHARE_FILE, share_file(tmp_path))], RECEIVED,
                        columns={SHARE_FILE: {"fee_amount": "Parent Name"}})
    assert raised.value.check["fee_total"] == 0.0 and raised.value.check["unreadable_amounts"] == 2


def test_matching_only_the_customer_asks_for_no_total(conn, tmp_path):
    make_members(conn)
    supplier = make_supplier(conn, name="Share Health", column_map={"Shareback Amount": "fee_amount"})
    files = [("October.xlsx", share_file(tmp_path))]
    with pytest.raises(ColumnChoiceRequiredError) as raised:
        jobs.create_job(conn, supplier, files, RECEIVED)
    assert raised.value.files[0]["missing"] == [["customer_name", "jde_number", "entity_code_hint", "account_id_hint"]]
    job = jobs.create_job(conn, supplier, files, RECEIVED, columns={"October.xlsx": {"customer_name": "Facility Name"}})
    assert job.status == "uploaded"


# --- a file in another layout altogether -----------------------------------------------

def test_headers_are_found_under_title_rows_when_nothing_is_mapped(conn, tmp_path):
    make_members(conn)
    supplier = make_supplier(conn, name="Template Co", column_map=TEMPLATE_MAP)
    name = "Template Co 2026.11.16 9.00 Ledger.xlsx"
    files = [(name, content(tmp_path, [*ORDER_TITLES, ORDER_HEADER, *ORDER_ROWS]))]
    with pytest.raises(ColumnChoiceRequiredError) as raised:
        jobs.create_job(conn, supplier, files, RECEIVED)
    (choice,) = raised.value.files
    assert choice["headers"] == ORDER_HEADER and choice["found"] == {}
    assert choice["missing"] == [["fee_amount"], ["customer_name", "jde_number", "entity_code_hint", "account_id_hint"]]
    assert choice["expected"] == {"entity_code_hint": ["Premier Entity Code"], "fee_amount": ["Total Revenue"],
                                  "sales_amount": ["Volume"]}
    assert "reads the fee amount and the customer from" in raised.value.message

    picked = {name: {"fee_amount": "Rebate", "customer_name": "Customer Facility", "process_date": "Order Date"}}
    job = jobs.run_job(conn, jobs.create_job(conn, supplier, files, RECEIVED, columns=picked).id)
    assert job.row_count == 2 and job.reconciliation.input.revenue == pytest.approx(9.0)
    assert any("Column headers found on row 3" in m for m in _messages(conn, job.id))


def test_one_matched_column_is_enough_to_find_the_header_row(conn, tmp_path):
    supplier = make_supplier(conn, name="Template Co", column_map={"Customer Facility": "customer_name",
                                                                     "Total Revenue": "fee_amount"})
    path = tmp_path / "f.xlsx"
    path.write_bytes(content(tmp_path, [["Customer Facility report"], [], ORDER_HEADER, *ORDER_ROWS]))
    profile = dict(conn.execute("SELECT * FROM supplier_profile WHERE id = ?", (supplier,)).fetchone())
    check = check_columns(str(path), profile, conn, columns={"fee_amount": "rebate"})    # case does not matter
    assert (check.header_row, check.missing, check.found["fee_amount"]) == (2, [], "Rebate")
    df, _ = read_supplier_file(str(path), profile, conn, columns={"fee_amount": "Rebate"})
    assert list(df["fee_amount"]) == ["6", "3"]


def test_a_supplier_with_a_fee_rate_needs_the_fee_or_the_sales(conn, tmp_path):
    make_members(conn)
    supplier = make_supplier(conn, name="Rate Co", column_map={"Customer Facility": "customer_name"})
    conn.execute("UPDATE supplier_profile SET fee_rate = 0.03 WHERE id = ?", (supplier,))
    conn.commit()
    name = "Rate Co 2026.11.16 9.00 Ledger.xlsx"
    files = [(name, content(tmp_path, [ORDER_HEADER, *ORDER_ROWS]))]
    with pytest.raises(ColumnChoiceRequiredError) as raised:
        jobs.create_job(conn, supplier, files, RECEIVED)
    assert raised.value.files[0]["missing"] == [["fee_amount", "sales_amount"]]
    # 3% of 300.00 is the 9.00 deposit.
    job = jobs.create_job(conn, supplier, files, RECEIVED, columns={name: {"sales_amount": "Net Amount"}})
    assert jobs.run_job(conn, job.id).reconciliation.input.revenue == pytest.approx(9.0)


def test_a_matched_column_takes_the_place_of_the_mapped_one_only_where_it_is(conn, sid, tmp_path):
    old = content(tmp_path, [SHARE_HEADER[:-1] + ["Fee Share"], *SHARE_ROWS], "old.xlsx")
    files = [("Share 2026.12.03 90.00 Ledger.xlsx", share_file(tmp_path)), ("old layout.xlsx", old)]
    with pytest.raises(ColumnChoiceRequiredError) as raised:
        jobs.create_job(conn, sid, files, RECEIVED)
    assert [f["file_name"] for f in raised.value.files] == [files[0][0]]      # the old layout needs nothing
    picked = {files[0][0]: {"fee_amount": "Shareback Amount"}}
    job = jobs.run_job(conn, jobs.create_job(conn, sid, files, RECEIVED, columns=picked).id)
    assert job.reconciliation.input.revenue == pytest.approx(90.0)


# --- what is refused -------------------------------------------------------------------

def test_matched_columns_have_to_be_in_the_file(conn, sid, tmp_path):
    files = [(SHARE_FILE, share_file(tmp_path))]

    def create(columns):
        return jobs.create_job(conn, sid, files, RECEIVED, columns=columns)

    with pytest.raises(InvalidInputError, match="has no column named 'Shareback'. Its columns: Parent Name, "):
        create({SHARE_FILE: {"fee_amount": "Shareback"}})
    with pytest.raises(InvalidInputError, match="not an uploaded file"):
        create({"Other.xlsx": {"fee_amount": "Shareback Amount"}})
    with pytest.raises(InvalidInputError, match="'fee' is not a field"):
        create({SHARE_FILE: {"fee": "Shareback Amount"}})
    with pytest.raises(InvalidInputError, match="'Admin Fee' is matched to more than one field"):
        create({SHARE_FILE: {"fee_amount": "Admin Fee", "sales_amount": "Admin Fee"}})
    assert _stored(tmp_path) == []


def test_tier_c_uploads_are_not_checked_for_columns(conn, tmp_path):
    pivot = make_supplier(conn, name="Komet", job_type="pivot_allocation", column_map=SHARE_MAP)
    job = jobs.create_job(conn, pivot, [("Komet.xlsx", content(tmp_path, [ORDER_HEADER, *ORDER_ROWS]))], RECEIVED)
    assert job.status == "uploaded"


# --- the API -----------------------------------------------------------------------------

def test_the_api_lists_the_columns_to_match_and_takes_the_choice(conn, sid, tmp_path):
    upload = {"files": (SHARE_FILE, share_file(tmp_path), XLSX)}
    data = {"supplier_profile_id": str(sid), "date_received": "2026-12-03"}
    with TestClient(create_app()) as client:
        r = client.post("/api/jobs", files=upload, data=data)
        assert r.status_code == 422
        (choice,) = r.json()["column_choices"]
        assert choice["file_name"] == SHARE_FILE and choice["missing"] == [["fee_amount"]]
        assert choice["headers"] == SHARE_HEADER and choice["sheets"] == ["Sheet"] and choice["sheet"] == "Sheet"
        assert client.get("/api/jobs").json() == []

        r = client.post("/api/jobs", files=upload, data={**data, "columns": "Admin Fee"})
        assert r.status_code == 422 and "columns must be a JSON object" in r.json()["detail"]

        wrong = '{"%s": {"fee_amount": "Admin Fee"}}' % SHARE_FILE
        r = client.post("/api/jobs", files=upload, data={**data, "columns": wrong})
        assert r.status_code == 422
        assert r.json()["fee_total_check"] == {"fee_total": 90.0, "deposit_amount": 45.0, "row_count": 2,
                                               "unreadable_amounts": 0}
        r = client.post("/api/jobs", files=upload, data={**data, "columns": wrong, "confirmed_fee_total": "90.0"})
        assert r.status_code == 202

        right = '{"%s": {"fee_amount": "Shareback Amount"}}' % SHARE_FILE
        r = client.post("/api/jobs", files=upload, data={**data, "columns": right, "remember_columns": "true"})
        assert r.status_code == 202
        assert client.post("/api/jobs", files=upload, data=data).status_code == 202      # remembered
