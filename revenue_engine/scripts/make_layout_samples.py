"""
Write fake sample files in the layouts clients send that are not a plain
header-plus-rows sheet. Every name, number and amount is made up; only the
layouts (titles, header text, column order) follow real files.

    python scripts/make_layout_samples.py [output_dir]     # default samples/layouts

Files written (see LAYOUTS for what each one exercises):
  Northwind Dental 2026.10.29 344.36 Ledger.csv   bank export, one ACH credit per file
  Bank Transaction Search 2026.10.29.xlsx         bank "Transaction Search Results": two rows per deposit
  Lakeshore Fire Supply 2026.10.15 181.78 Ledger.xlsx   report with title rows, totals and a stated fee %
  Brightwell Labs 2026.04.20 11.43 Ledger.xlsx    wide item-level detail, 36 columns, wrapped headers
"""

import csv
import sys
from datetime import date, datetime
from pathlib import Path

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill

DEFAULT_DIR = Path(__file__).parent.parent / "samples" / "layouts"

BANK_CSV_NAME = "Northwind Dental 2026.10.29 344.36 Ledger.csv"
BANK_SEARCH_NAME = "Bank Transaction Search 2026.10.29.xlsx"
REPORT_NAME = "Lakeshore Fire Supply 2026.10.15 181.78 Ledger.xlsx"
WIDE_NAME = "Brightwell Labs 2026.04.20 11.43 Ledger.xlsx"

ACCOUNT_NAME = "EXAMPLE PURCHASING LLC"
ACCOUNT_NUMBER = "4620000000"

BANK_HEADERS = ["AsOfDate", "BankId", "AccountNumber", "AccountName", "BaiControl", "Currency", "Transaction",
                "Reference", "Amount", "Description"]


def ach_description(company: str, company_id: str, cust_id: str = "", desc: str = "PAYMENTS", sec: str = "CCD",
                    addenda: str = "No Addenda") -> str:
    """The bank's free-text line for an ACH credit; the payor is the 'Comp Name'."""
    cust = f"Cust ID: {cust_id} " if cust_id else ""
    return (f"ACH CREDIT RECEIVED - {cust}Desc: {desc} Comp Name: {company} Comp ID: {company_id} SEC: {sec} "
            f"Cust Name: EXAMPLE PURCHASI Date: 10-29-26 Time: 05:50 AM Addenda: {addenda}")


# (company, company id, cust id, desc, sec, addenda, reference, amount, category typed in by hand)
DEPOSITS = [
    ("HARBORVIEW HEALTH", "6330000001", "261000000001", "PAYMENT", "PPD", "No Addenda", "26300000000079", 49.66,
     "Rebates"),
    ("CEDARLOOM COMPANY", "1560000002", "", "PAYMENTS", "CCD", "No Addenda", "26300000000135", 882.87,
     "GPO & Admin"),
    ("NORTHWIND DENTAL INC", "1000000003", "82000000", "EDI PAYMTS", "CTX", "See EDI Report", "26300000000313",
     6749.51, "GPO & Admin"),
]


def write_bank_csv(path: Path) -> None:
    """One ACH credit. Bank and reference numbers carry a leading apostrophe, as the bank writes them."""
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(BANK_HEADERS)
        w.writerow(["10/29/2026", "'000000000", ACCOUNT_NUMBER, ACCOUNT_NAME, "145", "USD", "ACH Credits",
                    "'26300000000917", "344.36",
                    ach_description("NORTHWIND DENTAL INC", "1000000003", "82000000", "EDI PAYMTS", "CTX",
                                    "See EDI Report")])


def write_bank_search(path: Path) -> None:
    """Title in row 1, headers in row 2, then two rows per deposit: the values, then the description
    (merged across the sheet) with a category typed next to it in column H."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Transaction Search Results"
    ws["A1"] = "Transaction Search Results"
    ws["A1"].font = Font(bold=True, size=14, color="1E7B1E")
    ws.append(["Date", "Acct #", "Acct Name", "Currency", "Transaction", "Reference #", "Amount"])
    grey = PatternFill("solid", fgColor="BFBFBF")
    for company, comp_id, cust_id, desc, sec, addenda, reference, amount, category in DEPOSITS:
        ws.append([datetime(2026, 10, 29), int(ACCOUNT_NUMBER), ACCOUNT_NAME, "USD", "ACH Credits",
                   int(reference), amount])
        for cell in ws[ws.max_row]:
            cell.fill = grey
        ws.cell(row=ws.max_row, column=1).number_format = "mm/dd/yyyy"
        ws.append([ach_description(company, comp_id, cust_id, desc, sec, addenda)])
        row = ws.max_row
        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=7)
        ws.cell(row=row, column=1).alignment = Alignment(wrap_text=True)
        ws.cell(row=row, column=8, value=category)
    wb.save(path)


REPORT_CUSTOMERS = [("79001EMS", "City of Maplewood EMS", 6059.37)]
REPORT_FEE_RATE = 0.03


def write_report(path: Path, customers=REPORT_CUSTOMERS) -> None:
    """A printed-style report: title rows, a grand total above the table, the table header in row 10,
    then 'Total:', the fee percentage and the fee due."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Bid Purchases"
    total = round(sum(c[2] for c in customers), 2)
    ws["B3"] = "Contract: EXAMPLE"
    ws["B5"] = "Bid Purchases for  7/1/2026 - 9/30/2026"
    for ref in ("B3", "B5"):
        ws[ref].font = Font(bold=True, size=14)
        ws[ref].alignment = Alignment(horizontal="center")
    ws.merge_cells("B3:E3")
    ws.merge_cells("B5:E5")
    ws["E9"] = total
    header_row = 10
    for col, text in ((1, "Customer ID"), (2, "Name"), (5, "Extension")):
        cell = ws.cell(row=header_row, column=col, value=text)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="333333")
    ws.merge_cells(start_row=header_row, start_column=2, end_row=header_row, end_column=4)
    row = header_row
    for customer_id, name, extension in customers:
        row += 1
        ws.cell(row=row, column=1, value=customer_id)
        ws.cell(row=row, column=2, value=name)
        ws.merge_cells(start_row=row, start_column=2, end_row=row, end_column=4)
        ws.cell(row=row, column=5, value=extension)
    ws.cell(row=row + 2, column=4, value="Total:")
    ws.cell(row=row + 2, column=5, value=total)
    ws.cell(row=row + 5, column=2, value="Administrative Fee % of Sales")
    ws.cell(row=row + 5, column=5, value=REPORT_FEE_RATE).number_format = "0%"
    ws.cell(row=row + 6, column=2, value="Total Administrative Fees Due for 3rd Quarter 2026")
    ws.cell(row=row + 6, column=5, value=round(total * REPORT_FEE_RATE, 2))
    for r in range(9, row + 7):
        ws.cell(row=r, column=5).number_format = ws.cell(row=r, column=5).number_format \
            if r == row + 5 else '"$"#,##0.00'
    wb.save(path)


WIDE_HEADERS = [
    "MONTH", "SUPPLIER\nNAME", "START\nDATE", "END DATE", "CONTRACT\nNUMBER", "CUSTOMER NAME", "ADDRESS", "CITY",
    "ST", "ZIP", "DEA", "HIN", "GPO ID", "CUSTOMER\nNUMBER", "WAC\nCOST/UNIT", "INVOICE\nCOST/\nUNIT",
    "QUANTITY\nPURCHASED", "SALES", "SALES_CR", "AFP", "ADMIN\nFEE", "PRICE\nEFFECTIVE\nDATE", "Vendor\nItem #",
    "PRODUCT\nDESCRIPTION", "UPC", "NDC", "DISTRIBUTOR'S\nITEM\nNUMBER", "INVOICE #", "INVOICE\nDATE",
    "PURCHASE\nDATE", "SHIP DATE", "Category", "DIRECT OR\nINDIRECT", "DEBIT\nMEMO #", "WHOLESALER\nDISTRIBUTOR",
    "Manufacturer ID",
]

# (invoice date, customer name, address, city, st, zip, customer number, qty, unit price, item, description)
WIDE_LINES = [
    (date(2026, 1, 21), "Prairie Wind Pain Clinic", "100 N Example Ave", "Elk Grove", "OK", "73000", "4240001", 1,
     127.00, "B902-10TS", "Cup Specimen 90ml"),
    (date(2026, 1, 5), "Prairie Wind Pain Clinic", "100 N Example Ave", "Elk Grove", "OK", "73000", "4240001", 1,
     127.00, "B902-10TS", "Cup Specimen 90ml"),
    (date(2026, 2, 11), "Juniper Family Practice", "22 Sample Rd", "Red Mesa", "NM", "87000", "4240002", 1,
     127.00, "B902-10TS", "Cup Specimen 90ml"),
]


def write_wide(path: Path, lines=WIDE_LINES) -> None:
    """Item-level detail, one invoice line per row, 36 columns with wrapped headers and blank columns."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Detail"
    ws.append(WIDE_HEADERS)
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1F2A3C")
        cell.alignment = Alignment(wrap_text=True)
    for invoice_date, name, address, city, st, zip_code, number, qty, price, item, description in lines:
        sales = round(qty * price, 2)
        ws.append([
            invoice_date, "Brightwell", date(2026, 1, 1), date(2026, 3, 31), "EXBRIGHT01", name, address, city, st,
            zip_code, "FS0000000", None, None, number, 138.27, price, qty, sales, None, 0.03, round(sales * 0.03, 2),
            date(2026, 1, 1), item, description, "840000000000", None, None, None, invoice_date, invoice_date, None,
            "Lab Supplies", "INDIRECT", "2380000", "EXAMPLE DISTRIBUTING", "BRTWL",
        ])
        r = ws.max_row
        for col in (1, 3, 4, 22, 29, 30):
            ws.cell(row=r, column=col).number_format = "m/d/yyyy"
        for col in (15, 16, 18, 21):
            ws.cell(row=r, column=col).number_format = '"$"#,##0.00'
        ws.cell(row=r, column=20).number_format = "0%"
    wb.save(path)


def write_all(directory: Path) -> dict[str, Path]:
    directory.mkdir(parents=True, exist_ok=True)
    paths = {name: directory / name for name in (BANK_CSV_NAME, BANK_SEARCH_NAME, REPORT_NAME, WIDE_NAME)}
    write_bank_csv(paths[BANK_CSV_NAME])
    write_bank_search(paths[BANK_SEARCH_NAME])
    write_report(paths[REPORT_NAME])
    write_wide(paths[WIDE_NAME])
    return paths


if __name__ == "__main__":
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_DIR
    for p in write_all(out).values():
        print(p)
