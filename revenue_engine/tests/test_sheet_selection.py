"""
Workbooks with several tabs: the tab holding the supplier's table is found from the column map
(engine.file_reader.choose_sheet), and the user is asked only when tabs tie.
"""

from datetime import date

import openpyxl
import pytest
from fastapi.testclient import TestClient

from api.main import create_app
from core import column_maps, jobs
from core.errors import InvalidInputError, SheetChoiceRequiredError
from engine.file_reader import choose_sheet, list_sheets, read_supplier_file

from .conftest import COLUMN_MAP, FILE_ROWS, make_members, make_supplier

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
HEADER = list(COLUMN_MAP.keys())
COVER = [["Acme Supply"], ["Quarterly admin fee report"], ["Customer", "see the Detail tab"]]
SUMMARY = [["Summary by state"], ["State", "Fee"], ["TX", 270.0], ["NM", 30.0]]


def table(rows=FILE_ROWS):
    return [HEADER, *[list(r) for r in rows]]


def workbook(path, tabs: dict[str, list[list]], hidden=()):
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for name, rows in tabs.items():
        ws = wb.create_sheet(name)
        for row in rows:
            ws.append(row)
        if name in hidden:
            ws.sheet_state = "hidden"
    wb.save(path)
    return path


@pytest.fixture(autouse=True)
def _dirs(tmp_path, monkeypatch):
    monkeypatch.setenv("REVENUE_UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setenv("REVENUE_OUTPUT_DIR", str(tmp_path / "outputs"))


@pytest.fixture
def supplier_id(conn):
    make_members(conn)
    return make_supplier(conn, column_map=COLUMN_MAP)


def _profile(conn, supplier_id, **settings):
    for key, value in settings.items():
        conn.execute(f"UPDATE supplier_profile SET {key} = ? WHERE id = ?", (value, supplier_id))
    conn.commit()
    return dict(conn.execute("SELECT * FROM supplier_profile WHERE id = ?", (supplier_id,)).fetchone())


def _messages(conn, job_id):
    return [e.message for e in jobs.list_exceptions(conn, job_id)]


def _uploaded_files(tmp_path):
    folder = tmp_path / "uploads"
    return list(folder.iterdir()) if folder.exists() else []


# --- finding the tab ---------------------------------------------------------------

def test_the_data_tab_is_read_when_it_is_not_first(conn, supplier_id, tmp_path):
    path = workbook(tmp_path / "f.xlsx", {"Cover": COVER, "Summary": SUMMARY, "Detail": table()})
    df, warnings = read_supplier_file(str(path), _profile(conn, supplier_id), conn)
    assert list(df["customer_name"]) == [r[0] for r in FILE_ROWS]
    assert "Read tab 'Detail', not the first tab ('Cover'): it holds the supplier's columns." in warnings


def test_a_single_tab_or_a_first_data_tab_reads_as_before(conn, supplier_id, tmp_path):
    profile = _profile(conn, supplier_id)
    for tabs in ({"Sheet1": table()}, {"Detail": table(), "Notes": COVER}):
        _, warnings = read_supplier_file(str(workbook(tmp_path / "f.xlsx", tabs)), profile, conn)
        assert not any("tab" in w.lower() for w in warnings)


def test_the_sheet_name_setting_wins_when_the_file_has_that_tab(conn, supplier_id, tmp_path):
    path = workbook(tmp_path / "f.xlsx", {"Jan": table(FILE_ROWS[:1]), "Feb": table(FILE_ROWS[1:])})
    df, warnings = read_supplier_file(str(path), _profile(conn, supplier_id, sheet_name=" feb "), conn)
    assert len(df) == 3 and not any("tab" in w.lower() for w in warnings)


def test_a_renamed_tab_is_found_instead_of_failing(conn, supplier_id, tmp_path):
    path = workbook(tmp_path / "f.xlsx", {"Cover": COVER, "Detail Q3": table()})
    df, warnings = read_supplier_file(str(path), _profile(conn, supplier_id, sheet_name="Detail Q2"), conn)
    assert len(df) == len(FILE_ROWS)
    assert ("Tab 'Detail Q2' (the supplier's sheet name setting) is not in this file; "
            "read tab 'Detail Q3' instead.") in warnings


def test_hidden_tabs_are_not_read(conn, supplier_id, tmp_path):
    path = workbook(tmp_path / "f.xlsx", {"Old": table(FILE_ROWS[:1]), "Current": table()}, hidden=("Old",))
    assert list_sheets(str(path)) == ["Current"]
    df, warnings = read_supplier_file(str(path), _profile(conn, supplier_id), conn)
    assert len(df) == len(FILE_ROWS)
    assert "Read tab 'Current', not the first tab ('Old'): the first tab is hidden." in warnings


def test_tabs_that_tie_are_not_guessed(conn, supplier_id, tmp_path):
    path = workbook(tmp_path / "f.xlsx", {"Cover": COVER, "Jan": table(FILE_ROWS[:2]), "Feb": table(FILE_ROWS[2:])})
    choice = choose_sheet(str(path), supplier_id, None, conn)
    assert (choice.ambiguous, choice.candidates, choice.sheets) == (True, ["Jan", "Feb"], ["Cover", "Jan", "Feb"])
    with pytest.raises(ValueError, match=r"More than one tab holds the supplier's columns \('Jan', 'Feb'\)"):
        read_supplier_file(str(path), _profile(conn, supplier_id), conn)
    df, warnings = read_supplier_file(str(path), _profile(conn, supplier_id), conn, sheet="Feb")
    assert len(df) == 2 and "Read tab 'Feb', chosen at upload." in warnings


def test_no_tab_with_the_columns_fails_like_a_wrong_file(conn, supplier_id, tmp_path):
    path = workbook(tmp_path / "f.xlsx", {"Cover": [["Report"]], "Notes": [["Nothing here"]]})
    assert choose_sheet(str(path), supplier_id, None, conn).sheet == "Cover"
    with pytest.raises(ValueError, match="Required columns not found"):
        read_supplier_file(str(path), _profile(conn, supplier_id), conn)


def test_a_csv_has_no_tabs(conn, supplier_id, tmp_path):
    path = tmp_path / "f.csv"
    path.write_text(",".join(HEADER) + "\n" + ",".join(map(str, FILE_ROWS[0])) + "\n")
    assert list_sheets(str(path)) == []
    df, warnings = read_supplier_file(str(path), _profile(conn, supplier_id), conn, sheet="Detail")
    assert len(df) == 1 and not any("tab" in w.lower() for w in warnings)


# --- through a job -------------------------------------------------------------------

def test_a_job_reads_the_data_tab_and_logs_which(conn, supplier_id, tmp_path):
    path = workbook(tmp_path / "f.xlsx", {"Cover": COVER, "Detail": table()})
    job = jobs.create_job(conn, supplier_id, [("Acme.xlsx", path.read_bytes())], date(2025, 7, 2))
    job = jobs.run_job(conn, job.id)
    assert (job.row_count, job.total_revenue) == (4, 270.0)      # the unmatched customer is in review
    assert any("Read tab 'Detail', not the first tab ('Cover')" in m for m in _messages(conn, job.id))


def test_a_job_with_tied_tabs_asks_for_a_choice_and_stores_nothing(conn, supplier_id, tmp_path):
    content = workbook(tmp_path / "f.xlsx", {"Jan": table(FILE_ROWS[:2]), "Feb": table(FILE_ROWS[2:])}).read_bytes()
    plain = workbook(tmp_path / "g.xlsx", {"Sheet1": table(FILE_ROWS[:1])}).read_bytes()
    files = [("Months.xlsx", content), ("Extra.xlsx", plain)]
    with pytest.raises(SheetChoiceRequiredError) as raised:
        jobs.create_job(conn, supplier_id, files, date(2025, 7, 2))
    assert raised.value.files == [{"file_name": "Months.xlsx", "sheets": ["Jan", "Feb"], "candidates": ["Jan", "Feb"]}]
    assert raised.value.message.startswith("Months.xlsx: More than one tab")
    assert jobs.list_jobs(conn) == [] and _uploaded_files(tmp_path) == []

    with pytest.raises(InvalidInputError, match="has no tab named 'Mar'. Its tabs: Jan, Feb."):
        jobs.create_job(conn, supplier_id, files, date(2025, 7, 2), sheets={"Months.xlsx": "Mar"})
    with pytest.raises(InvalidInputError, match="not an uploaded file"):
        jobs.create_job(conn, supplier_id, files, date(2025, 7, 2), sheets={"Other.xlsx": "Jan"})
    assert _uploaded_files(tmp_path) == []

    job = jobs.create_job(conn, supplier_id, files, date(2025, 7, 2), sheets={"Months.xlsx": "feb"})
    job = jobs.run_job(conn, job.id)
    assert job.reconciliation.input.rows_per_file == {"Months.xlsx": 2, "Extra.xlsx": 1}
    assert any(m == "Months.xlsx: Read tab 'Feb', chosen at upload." for m in _messages(conn, job.id))


def test_the_api_lists_the_tabs_to_choose_from(conn, supplier_id, tmp_path):
    content = workbook(tmp_path / "f.xlsx", {"Jan": table(FILE_ROWS[:2]), "Feb": table(FILE_ROWS[2:])}).read_bytes()
    data = {"supplier_profile_id": str(supplier_id), "date_received": "2025-07-02"}
    with TestClient(create_app()) as client:
        r = client.post("/api/jobs", files={"files": ("Months.xlsx", content, XLSX)}, data=data)
        assert r.status_code == 422
        assert r.json()["sheet_choices"] == [
            {"file_name": "Months.xlsx", "sheets": ["Jan", "Feb"], "candidates": ["Jan", "Feb"]}]
        assert "More than one tab" in r.json()["detail"]

        r = client.post("/api/jobs", files={"files": ("Months.xlsx", content, XLSX)}, data={**data, "sheets": "Jan"})
        assert r.status_code == 422 and "sheets must be a JSON object" in r.json()["detail"]
        r = client.post("/api/jobs", files={"files": ("Months.xlsx", content, XLSX)},
                        data={**data, "sheets": '{"Months.xlsx": "Jan"}'})
        assert r.status_code == 202


def test_tier_c_uploads_are_not_asked_for_a_tab(conn, supplier_id, tmp_path):
    pivot = make_supplier(conn, name="Komet", job_type="pivot_allocation", column_map=COLUMN_MAP)
    content = workbook(tmp_path / "f.xlsx", {"Jan": table(), "Feb": table()}).read_bytes()
    assert jobs.create_job(conn, pivot, [("Komet.xlsx", content)], date(2025, 7, 2)).status == "uploaded"


# --- column map suggestions ------------------------------------------------------------

def test_column_map_suggestions_come_from_the_data_tab(conn, tmp_path):
    sid = make_supplier(conn, name="New Supplier")
    path = workbook(tmp_path / "sample.xlsx", {"Cover": COVER, "Detail": table()})
    found = {m.source_column: m.canonical_field for m in column_maps.infer_from_sample(conn, sid, str(path))}
    assert {"Customer": "customer_name", "City": "city", "Zip": "zip", "Fee": "fee_amount"}.items() <= found.items()
