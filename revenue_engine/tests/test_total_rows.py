"""
Total, subtotal and note rows in supplier files (engine/total_rows.py): left
out of the input, never sent to member review, and checked against the rows
above them. Synthetic data only (tests/fixtures.py).
"""

import pandas as pd
import pytest

from engine.exporter import build_exception_frames
from engine.processor import process_job
from engine.reconciliation import input_totals_from_json
from engine.total_rows import DROP_LABELED_TOTAL, DROP_NO_CONTENT, DROP_SUM_TOTAL, find_total_rows, is_total_label

from .conftest import FILE_NAME, FILE_ROWS, create_job_row, write_supplier_file

GH = FILE_ROWS[:2]          # General Hospital: fee 150, sales 1,500
OTHERS = FILE_ROWS[2:]      # Mercy + Zyxw: fee 150, sales 1,500
# Whole file: fee 300, sales 3,000


def _blank_row(label=None, fee=None, sales=None, date=None):
    return (label, None, None, None, None, fee, sales, date)


def _run(conn, seeded, tmp_path, rows):
    path = write_supplier_file(tmp_path / FILE_NAME, rows)
    job_id = create_job_row(conn, seeded["supplier_id"], path)
    result = process_job(conn=conn, job_id=job_id)
    return job_id, result


def _review_names(conn, job_id):
    return {r["customer_name_sample"] for r in conn.execute(
        "SELECT customer_name_sample FROM member_review_item WHERE job_id = ?", (job_id,))}


def _logs(conn, job_id, exc_type):
    return [dict(r) for r in conn.execute(
        "SELECT message, severity FROM exception WHERE job_id = ? AND exception_type = ?", (job_id, exc_type))]


def _input(conn, job_id):
    raw = conn.execute("SELECT reconciliation_json FROM revenue_job WHERE id = ?", (job_id,)).fetchone()[0]
    return input_totals_from_json(raw)


@pytest.mark.parametrize("label", ["Total", "GRAND TOTAL", "Totals:", "Sub-Total"])
def test_labeled_total_at_bottom_is_left_out(conn, seeded, tmp_path, label):
    job_id, result = _run(conn, seeded, tmp_path, FILE_ROWS + [_blank_row(label, 300.00, 3000.00)])

    assert result["row_count"] == 4
    assert result["reconciliation"].balanced
    assert _review_names(conn, job_id) == {"Zyxw Qvbn Clinic"}
    totals = _input(conn, job_id)
    assert (totals.revenue, totals.volume) == (300.00, 3000.00)
    assert (totals.dropped_rows, totals.dropped_revenue) == (1, 300.00)
    assert totals.dropped_by_reason == {DROP_LABELED_TOTAL: 1}
    [check] = _logs(conn, job_id, "file_total_check")
    assert check["severity"] == "info" and "matches the rows above" in check["message"]


def test_unlabeled_total_that_adds_up_is_left_out(conn, seeded, tmp_path):
    job_id, result = _run(conn, seeded, tmp_path, FILE_ROWS + [_blank_row(None, 300.00, 3000.00)])

    assert result["row_count"] == 4
    assert result["reconciliation"].balanced
    assert _review_names(conn, job_id) == {"Zyxw Qvbn Clinic"}
    assert _input(conn, job_id).dropped_by_reason == {DROP_SUM_TOTAL: 1}


def test_subtotals_and_grand_total_are_all_left_out(conn, seeded, tmp_path):
    rows = (GH + [_blank_row("General Hospital Total", 150.00, 1500.00)]
            + OTHERS + [_blank_row(None, 150.00, 1500.00)]          # unlabeled subtotal
            + [_blank_row("Grand Total", 300.00, 3000.00)])
    job_id, result = _run(conn, seeded, tmp_path, rows)

    assert result["row_count"] == 4
    assert result["reconciliation"].balanced
    totals = _input(conn, job_id)
    assert totals.dropped_rows == 3
    assert totals.dropped_by_reason == {DROP_LABELED_TOTAL: 2, DROP_SUM_TOTAL: 1}
    assert "3 total rows matched" in _logs(conn, job_id, "file_total_check")[0]["message"]


def test_row_without_customer_details_that_adds_up_to_nothing_is_an_exception(conn, seeded, tmp_path):
    job_id, result = _run(conn, seeded, tmp_path, FILE_ROWS + [_blank_row(None, 75.00, None)])

    assert result["row_count"] == 5
    assert result["reconciliation"].balanced          # its 75.00 is counted as an exception
    assert _review_names(conn, job_id) == {"Zyxw Qvbn Clinic"}
    row = dict(conn.execute(
        "SELECT match_status, fee_amount FROM revenue_row WHERE job_id = ? AND customer_name IS NULL", (job_id,)
    ).fetchone())
    assert row == {"match_status": "no_identity", "fee_amount": 75.00}
    [log] = _logs(conn, job_id, "no_customer_details")
    assert log["severity"] == "warning"

    job = dict(conn.execute("SELECT * FROM revenue_job WHERE id = ?", (job_id,)).fetchone())
    exceptions = build_exception_frames(conn, job)["Exceptions"]
    assert "No customer name, account number or ID in the file" in set(exceptions["Reason"])


def test_labeled_total_that_does_not_add_up_is_left_out_with_a_warning(conn, seeded, tmp_path):
    job_id, result = _run(conn, seeded, tmp_path, FILE_ROWS + [_blank_row("Total", 999.00, None)])

    assert result["row_count"] == 4
    assert result["reconciliation"].balanced
    [log] = _logs(conn, job_id, "file_total_check")
    assert log["severity"] == "warning"
    assert "labeled 'Total'" in log["message"] and "revenue 300.00" in log["message"]


def test_customer_whose_name_starts_with_total_is_kept(conn, seeded, tmp_path):
    clinic = ("Total Care Clinic", "J400", "Austin", "TX", "78701", 10.00, 100.00, "2025-06-12")
    job_id, result = _run(conn, seeded, tmp_path, FILE_ROWS + [clinic])

    assert result["row_count"] == 5
    assert "Total Care Clinic" in _review_names(conn, job_id)
    assert _input(conn, job_id).dropped_rows == 0


def test_note_row_without_customer_or_amounts_is_left_out(conn, seeded, tmp_path):
    job_id, result = _run(conn, seeded, tmp_path, FILE_ROWS + [_blank_row(date="Prepared by accounting")])

    assert result["row_count"] == 4
    assert _input(conn, job_id).dropped_by_reason == {DROP_NO_CONTENT: 1}
    assert _review_names(conn, job_id) == {"Zyxw Qvbn Clinic"}


def test_supplier_blank_column_setting_still_applies(conn, seeded, tmp_path):
    conn.execute("UPDATE supplier_profile SET skip_rows_where_col_null = 'JDE' WHERE id = ?", (seeded["supplier_id"],))
    conn.commit()
    job_id, result = _run(conn, seeded, tmp_path, FILE_ROWS + [_blank_row("Total", 300.00, 3000.00)])

    assert result["row_count"] == 4
    totals = _input(conn, job_id)
    assert totals.dropped_by_reason == {"blank 'JDE'": 1}
    assert totals.dropped_detail[0]["reason"] == "blank 'JDE'"
    assert "1 blank 'JDE'" in _logs(conn, job_id, "dropped_rows")[0]["message"]

    job = dict(conn.execute("SELECT * FROM revenue_job WHERE id = ?", (job_id,)).fetchone())
    assert list(build_exception_frames(conn, job)["Dropped Rows"]["Reason"]) == ["blank 'JDE'"]


@pytest.mark.parametrize("value, expected", [
    ("Total", True), ("grand total", True), ("Subtotal", True), ("TOTALS:", True),
    ("Acme Total", True), ("Total for Acme", True),
    ("Total Care Clinic", False), ("Totally Kids Pediatrics", False), ("General Hospital", False), (None, False),
])
def test_total_label(value, expected):
    assert is_total_label(value) is expected


def test_row_with_only_a_name_and_no_amount_is_kept():
    df = pd.DataFrame({"customer_name": ["General Hospital", "Mercy"], "fee_amount": ["10", None]})
    assert not find_total_rows(df).drop.any()


def test_blank_row_at_the_top_is_not_a_total():
    df = pd.DataFrame({"customer_name": [None, "General Hospital"], "fee_amount": ["0", "0"]})
    assert not find_total_rows(df).drop.any()


def test_startup_forgets_not_a_member_decisions_on_total_rows(conn, seeded):
    from engine.db import _remove_total_row_non_members

    sid = seeded["supplier_id"]
    for jde, name in ((None, "Total"), (None, None), ("", "Grand Total"), (None, "Zyxw Qvbn Clinic"), ("J9", "Total")):
        conn.execute("INSERT INTO non_member (supplier_profile_id, jde_number, raw_name) VALUES (?, ?, ?)",
                     (sid, jde, name))
    conn.commit()

    _remove_total_row_non_members(conn)

    left = {(r["jde_number"], r["raw_name"]) for r in conn.execute("SELECT jde_number, raw_name FROM non_member")}
    assert left == {(None, "Zyxw Qvbn Clinic"), ("J9", "Total")}


def test_a_total_row_in_review_cannot_be_marked_not_a_member(conn, seeded, tmp_path):
    from core import reviews
    from core.errors import InvalidInputError
    from models.reviews import ReviewNotMember

    job_id, _ = _run(conn, seeded, tmp_path, FILE_ROWS)
    # A review item left from before total rows were set aside.
    conn.execute("UPDATE member_review_item SET jde_number = NULL, customer_name_sample = 'Total' WHERE job_id = ?",
                 (job_id,))
    conn.commit()
    item_id = conn.execute("SELECT id FROM member_review_item WHERE job_id = ?", (job_id,)).fetchone()[0]

    with pytest.raises(InvalidInputError, match="looks like a total row"):
        reviews.mark_not_member(conn, item_id, ReviewNotMember())
    assert conn.execute("SELECT COUNT(*) FROM non_member").fetchone()[0] == 0
