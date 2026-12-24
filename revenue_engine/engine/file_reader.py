"""
Supplier file reader for the Revenue Processing Engine.

Reads raw supplier files (XLSX, CSV) and maps their columns to canonical
field names using the supplier's column map from the database.

Handles:
- Column name normalization (case, whitespace)
- Multiple possible column names for the same field (via supplier_column_map)
- Header row offset (some suppliers put data on row 2+), found automatically when
  the configured row doesn't hold the mapped columns (report-style sheets with
  title rows above the table)
- Tab selection: the supplier's sheet name setting when the file has that tab, otherwise
  the visible tab that holds the supplier's mapped columns (choose_sheet)
- Summary row stripping (rows where a required column is NaN)
- One amount column per month ("monthly:" column map rules): each file row becomes one row per
  month, dated that month
"""

import csv
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional, Union

import openpyxl
import pandas as pd

from .normalizer import parse_amount, parse_month_from_header
from .total_rows import TotalCheck, find_total_rows

# Column added to every frame read by read_supplier_file_detailed(): the row's
# 1-based row number in the source spreadsheet (as Excel shows it).
SOURCE_ROW_COL = "__source_row"
# Column on ReadResult.dropped: why the row was left out (engine.total_rows DROP_*, or the supplier's blank column).
DROP_REASON_COL = "__drop_reason"


@dataclass
class ReadResult:
    df: pd.DataFrame                    # canonical + unmapped raw columns, plus SOURCE_ROW_COL
    warnings: list[str]
    # Summary/total rows left out (skip_rows_where_col_null, or found by engine.total_rows),
    # renamed to canonical columns like df, with DROP_REASON_COL. Fully empty rows are not kept.
    dropped: pd.DataFrame = field(default_factory=pd.DataFrame)
    # Each total row found, checked against the rows above it.
    total_checks: list[TotalCheck] = field(default_factory=list)


def _normalize_col(name: str) -> str:
    """Normalize a column name for comparison: strip, lowercase, collapse spaces."""
    return " ".join(str(name).strip().lower().split())


def read_raw_grid(file_path: str, sheet_name: Optional[str] = None) -> pd.DataFrame:
    """
    Read a sheet with no header interpretation — every cell as a grid position
    (row index, column index). Used by pivot_extractor.py for Tier C
    aggregate/pivot workpapers, where headers/labels can be anywhere on the
    sheet rather than a fixed header row.

    A CSV file (bank exports) is one grid of text cells; blank cells are None.
    """
    if Path(file_path).suffix.lower() == ".csv":
        rows = _csv_rows(file_path)
        width = max((len(r) for r in rows), default=0)
        return pd.DataFrame([[(c if c.strip() else None) for c in r] + [None] * (width - len(r)) for r in rows],
                            dtype=object)
    return pd.read_excel(file_path, sheet_name=sheet_name or 0, header=None)


def _csv_rows(file_path: str, limit: Optional[int] = None) -> list[list[str]]:
    """Rows of a CSV as lists of text, tolerant of a byte-order mark and of rows of different lengths."""
    rows: list[list[str]] = []
    with open(file_path, newline="", encoding="utf-8-sig", errors="replace") as f:
        for row in csv.reader(f):
            rows.append(row)
            if limit is not None and len(rows) >= limit:
                break
    return rows


# How far down a sheet the table's header row is looked for.
HEADER_SCAN_ROWS = 50


def peek_rows(file_path: str, sheet_name: Union[str, int] = 0, limit: int = HEADER_SCAN_ROWS) -> list[list]:
    """The first *limit* rows of a sheet as lists of cell values (None for blank), with no header handling."""
    suffix = Path(file_path).suffix.lower()
    if suffix == ".csv":
        return [[(c if c.strip() else None) for c in r] for r in _csv_rows(file_path, limit)]
    if suffix == ".xls":
        grid = pd.read_excel(file_path, sheet_name=sheet_name, header=None, nrows=limit, dtype=object)
        return [[None if pd.isna(v) else v for v in row] for row in grid.itertuples(index=False, name=None)]
    wb = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
    try:
        ws = wb.worksheets[sheet_name] if isinstance(sheet_name, int) else wb[sheet_name]
        return [list(row) for row in ws.iter_rows(min_row=1, max_row=limit, values_only=True)]
    finally:
        wb.close()


def _mapped_fields(row: list, col_map: dict[str, str], patterns: list[tuple[str, str]]) -> set[str]:
    """Canonical fields the supplier's column map finds among a row's cells, were it the header row."""
    found: set[str] = set()
    for cell in row:
        if cell is None:
            continue
        norm = _normalize_col(_cell_text(cell))
        if norm in col_map:
            found.add(col_map[norm])
            continue
        for substring, canonical in patterns:
            if substring in norm:
                found.add(canonical)
                break
    return found


def find_header_row(
    rows: list[list], configured: int, col_map: dict[str, str], patterns: list[tuple[str, str]],
    chosen: frozenset[str] = frozenset(),
) -> int:
    """
    The 0-based row that holds the table's column headers: the configured row unless another
    of *rows* holds more of the supplier's mapped columns. Report-style sheets put titles,
    dates and totals above the table, and how many can change from one file to the next.

    chosen: normalized headers a person picked at upload. They are header text for certain, so
            the row holding the most of them wins when the mapped columns don't settle it.
    """
    scores = [len(_mapped_fields(row, col_map, patterns)) for row in rows]
    configured_score = scores[configured] if configured < len(scores) else 0
    best = max(scores, default=0)
    # One matching cell is not enough to move the header: a title can contain a mapped word.
    if best > configured_score and best >= min(2, len(set(col_map.values()) | {c for _, c in patterns})):
        return scores.index(best)
    if chosen:
        hits = [sum(1 for c in row if c is not None and _normalize_col(_cell_text(c)) in chosen) for row in rows]
        if max(hits, default=0) > (hits[configured] if configured < len(hits) else 0):
            return hits.index(max(hits))
    return configured


def guess_header_row(rows: list[list]) -> Optional[int]:
    """
    The row that looks most like column headers when none of the supplier's mapped columns is on
    the sheet: the first row with the most text cells (two at least) and nothing but text.
    """
    best, best_count = None, 1
    for i, row in enumerate(rows):
        cells = [c for c in row if c is not None and str(c).strip()]
        if len(cells) > best_count and all(isinstance(c, str) for c in cells):
            best, best_count = i, len(cells)
    return best


def _is_csv(file_path: str) -> bool:
    return Path(file_path).suffix.lower() == ".csv"


def workbook_tabs(file_path: str) -> list[tuple[str, bool]]:
    """(tab name, is visible) for each worksheet of a workbook, in tab order. A CSV has none."""
    suffix = Path(file_path).suffix.lower()
    if suffix == ".csv":
        return []
    if suffix == ".xls":
        with pd.ExcelFile(file_path) as xl:
            return [(str(n), getattr(xl.book.sheet_by_name(n), "visibility", 0) == 0) for n in xl.sheet_names]
    wb = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
    try:
        return [(ws.title, ws.sheet_state == "visible") for ws in wb.worksheets]
    finally:
        wb.close()


def list_sheets(file_path: str) -> list[str]:
    """The workbook's visible tabs, in tab order ([] for a CSV)."""
    return [name for name, visible in workbook_tabs(file_path) if visible]


def _find_tab(names: list[str], wanted: str) -> Optional[str]:
    """The tab called *wanted*, ignoring case and surrounding spaces."""
    key = str(wanted).strip().lower()
    return next((n for n in names if n.strip().lower() == key), None)


def _peek_tabs(file_path: str, names: list[str], limit: int = HEADER_SCAN_ROWS) -> dict[str, list[list]]:
    """peek_rows for several tabs of one workbook, opened once."""
    if Path(file_path).suffix.lower() == ".xls":
        return {n: peek_rows(file_path, n, limit) for n in names}
    wb = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
    try:
        return {n: [list(row) for row in wb[n].iter_rows(min_row=1, max_row=limit, values_only=True)]
                for n in names}
    finally:
        wb.close()


@dataclass(frozen=True)
class SheetChoice:
    """Which tab of a workbook holds the supplier's table."""

    sheet: Union[str, int]                  # the tab to read (0: a CSV, or a workbook that could not be opened)
    sheets: list[str] = field(default_factory=list)       # the workbook's visible tabs, in tab order
    # Tabs that hold the supplier's columns equally well. More than one: a person has to choose.
    candidates: list[str] = field(default_factory=list)
    note: Optional[str] = None              # set when the tab read is not the one the settings point at

    @property
    def ambiguous(self) -> bool:
        return len(self.candidates) > 1


def choose_sheet(file_path: str, supplier_profile_id: int, configured: Optional[str], conn: object,
                 chosen: Optional[dict[str, str]] = None) -> SheetChoice:
    """
    The tab to read from a supplier file.

    The supplier's sheet name setting wins when the file has a tab of that name. Otherwise (no
    setting, or the tab was renamed) every visible tab is scored like find_header_row scores rows:
    by how many of the supplier's mapped columns its best row holds. The highest score wins; tabs
    that tie (one tab per month, say) are returned as candidates for a person to choose from.
    With one visible tab, or no tab holding any mapped column, it is the first visible tab.

    chosen: {normalized header: canonical field} picked at upload, scored like mapped columns.
    """
    if _is_csv(file_path):
        return SheetChoice(0)
    try:
        tabs = workbook_tabs(file_path)
    except Exception:
        return SheetChoice(configured or 0)      # unreadable: reading the file reports why
    names = [n for n, _ in tabs]
    visible = [n for n, is_visible in tabs if is_visible] or names
    if configured:
        match = _find_tab(names, configured)
        if match is not None:
            return SheetChoice(match, visible)
    if not visible:
        return SheetChoice(configured or 0)

    candidates: list[str] = []
    if len(visible) > 1:
        col_map = {**load_supplier_column_map(conn, supplier_profile_id), **(chosen or {})}
        patterns = (load_supplier_column_map_patterns(conn, supplier_profile_id)
                    + load_supplier_monthly_patterns(conn, supplier_profile_id))
        try:
            peeked = _peek_tabs(file_path, visible)
        except Exception:
            peeked = {}
        scores = {n: max((len(_mapped_fields(row, col_map, patterns)) for row in peeked.get(n, [])), default=0)
                  for n in visible}
        best = max(scores.values())
        if best > 0:
            candidates = [n for n in visible if scores[n] == best]
    sheet = candidates[0] if candidates else visible[0]

    note = None
    if configured:
        note = (f"Tab '{configured}' (the supplier's sheet name setting) is not in this file; "
                f"read tab '{sheet}' instead.")
    elif sheet != names[0]:
        why = "it holds the supplier's columns" if candidates else "the first tab is hidden"
        note = f"Read tab '{sheet}', not the first tab ('{names[0]}'): {why}."
    return SheetChoice(sheet, visible, candidates, note)


def sheet_choice_message(candidates: list[str]) -> str:
    """What to tell the user when tabs tie."""
    tabs = ", ".join(f"'{c}'" for c in candidates)
    return (f"More than one tab holds the supplier's columns ({tabs}). Upload the file again and choose "
            "the tab to process, or set the supplier's sheet name (Admin > Suppliers).")


_PATTERN_PREFIX = "contains:"
_MONTHLY_PREFIX = "monthly:"
# The fields a "monthly:" rule can fill: amounts, the only values that come one column per month.
MONTHLY_FIELDS = ("sales_amount", "fee_amount")


def load_supplier_column_map(
    conn: object,
    supplier_profile_id: int,
) -> dict[str, str]:
    """
    Load the column map for a supplier as {source_column_normalized: canonical_field}.

    Exact-match entries only. Entries whose source_column starts with
    "contains:" (see load_supplier_column_map_patterns) are excluded here.
    """
    rows = conn.execute(
        "SELECT source_column, canonical_field FROM supplier_column_map WHERE supplier_profile_id = ?",
        (supplier_profile_id,),
    ).fetchall()
    return {
        _normalize_col(r["source_column"]): r["canonical_field"]
        for r in rows
        if not str(r["source_column"]).strip().lower().startswith((_PATTERN_PREFIX, _MONTHLY_PREFIX))
    }


def load_supplier_column_map_patterns(
    conn: object,
    supplier_profile_id: int,
) -> list[tuple[str, str]]:
    """
    Load "contains:" pattern rules for a supplier as [(substring_normalized, canonical_field), ...].

    Used for supplier files whose real header text changes between deposits
    in a way exact-name mapping can't handle (e.g. Labcorp's revenue column
    is literally named "3Q 2025 Total Revenue", "1Q 2026 Total Revenue", ...
    — the quarter/year label is baked into the column name every period).
    A column map row with source_column = "contains:Total Revenue" matches
    any raw column whose normalized text contains "total revenue".
    """
    rows = conn.execute(
        "SELECT source_column, canonical_field FROM supplier_column_map WHERE supplier_profile_id = ?",
        (supplier_profile_id,),
    ).fetchall()
    patterns = []
    for r in rows:
        raw = str(r["source_column"]).strip()
        if raw.lower().startswith(_PATTERN_PREFIX):
            substring = _normalize_col(raw[len(_PATTERN_PREFIX):])
            patterns.append((substring, r["canonical_field"]))
    return patterns


def load_supplier_monthly_patterns(
    conn: object,
    supplier_profile_id: int,
) -> list[tuple[str, str]]:
    """
    Load "monthly:" rules for a supplier as [(substring_normalized, canonical_field), ...].

    For files that carry an amount as one column per month instead of one row per month (e.g.
    Labcorp's quarterly report: "Apr-26 CM Collected Revenue:", "May-26 ...", "Jun-26 ..."). A
    column map row with source_column = "monthly:Collected Revenue" takes every column whose header
    contains "collected revenue" and names a month (normalizer.parse_month_from_header), and the
    reader turns each file row into one row per month, dated the first of that month.
    """
    rows = conn.execute(
        "SELECT source_column, canonical_field FROM supplier_column_map WHERE supplier_profile_id = ?",
        (supplier_profile_id,),
    ).fetchall()
    rules = []
    for r in rows:
        raw = str(r["source_column"]).strip()
        if raw.lower().startswith(_MONTHLY_PREFIX) and r["canonical_field"] in MONTHLY_FIELDS:
            rules.append((_normalize_col(raw[len(_MONTHLY_PREFIX):]), r["canonical_field"]))
    return rules


def _monthly_columns(headers: list, rules: list[tuple[str, str]]) -> dict[str, list[tuple[object, str]]]:
    """{canonical field: [(raw column, 'YYYY-MM-01'), ...]} for the headers "monthly:" rules take."""
    found: dict[str, list[tuple[object, str]]] = {}
    for raw_col in headers:
        norm = _normalize_col(str(raw_col))
        for substring, canonical in rules:
            if substring in norm:
                month = parse_month_from_header(raw_col)
                if month:
                    found.setdefault(canonical, []).append((raw_col, month))
                    break
    return found


def _month_label(month: str) -> str:
    return datetime.strptime(month, "%Y-%m-%d").strftime("%b %Y")


def _numbers(values: pd.Series) -> pd.Series:
    return pd.to_numeric(values.map(parse_amount, na_action="ignore"), errors="coerce")


def _split_by_month(
    df: pd.DataFrame, month_values: dict[str, pd.DataFrame], derived_fee_rate: Optional[float],
) -> pd.DataFrame:
    """
    One row per file row per month, in file order: *month_values* is {canonical field: amounts, one
    column per month ('YYYY-MM-01'), indexed like df}. Each month's rows carry that month's amount(s)
    and the month as process_date. Every file row gets a row for every month, as when the rows are
    copied once per month by hand: a blank or zero amount is a 0.00 row.
    """
    from .constants import CANONICAL_FEE_AMOUNT, CANONICAL_PROCESS_DATE, CANONICAL_SALES_AMOUNT
    months = sorted({m for frame in month_values.values() for m in frame.columns})
    parts = []
    for month in months:
        part = df.copy()
        for field, frame in month_values.items():
            part[field] = frame[month].fillna(0.0) if month in frame.columns else 0.0
        if derived_fee_rate is not None:
            part[CANONICAL_FEE_AMOUNT] = part[CANONICAL_SALES_AMOUNT] * derived_fee_rate
        part[CANONICAL_PROCESS_DATE] = month
        parts.append(part)
    out = pd.concat(parts) if parts else df.iloc[0:0]
    return out.sort_values([SOURCE_ROW_COL, CANONICAL_PROCESS_DATE], kind="stable")


_STREAM_CHUNK = 100_000


def _cell_text(v) -> Optional[str]:
    """A cell as pd.read_excel(dtype=str) gives it: whole floats as ints, datetimes as 'YYYY-MM-DD HH:MM:SS'."""
    if v is None:
        return None
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    if isinstance(v, datetime):
        return str(pd.Timestamp(v))
    return str(v)


def _header_names(raw: tuple, width: int) -> list[str]:
    """pd.read_excel's names: blank -> 'Unnamed: i', repeats -> 'X.1', 'X.2'."""
    names, seen = [], {}
    for i in range(width):
        v = raw[i] if i < len(raw) else None
        name = f"Unnamed: {i}" if v is None else _cell_text(v)
        if name in seen:
            seen[name] += 1
            dup = f"{name}.{seen[name]}"
            while dup in seen:
                seen[name] += 1
                dup = f"{name}.{seen[name]}"
            seen[dup] = 0
            name = dup
        else:
            seen[name] = 0
        names.append(name)
    return names


def read_xlsx_streaming(
    file_path: str,
    sheet_name: Union[str, int] = 0,
    header_row: int = 0,
    max_columns: Optional[int] = None,
) -> pd.DataFrame:
    """
    Same frame as pd.read_excel(file_path, sheet_name, header=header_row, dtype=str), read row by row
    in chunks. pd.read_excel holds every cell of the sheet as a Python object at once (about 2 GB for
    a 1M-row Medline file); this stays well under 1 GB.
    """
    wb = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
    try:
        ws = wb.worksheets[sheet_name] if isinstance(sheet_name, int) else wb[sheet_name]
        rows = ws.iter_rows(values_only=True)
        for _ in range(header_row):
            next(rows, None)
        raw_header = next(rows, None)
        if raw_header is None:
            return pd.DataFrame(dtype="str")
        width = len(raw_header)
        while width and raw_header[width - 1] is None:
            width -= 1
        parts, buf, blank_run = [], [], []
        last_width = width

        def flush(chunk):
            cols = list(zip(*chunk)) if chunk else [()] * width
            parts.append(pd.DataFrame({i: pd.Series([_cell_text(v) for v in col], dtype="str")
                                       for i, col in enumerate(cols)}))

        for row in rows:
            # A row may be wider than the header (data in unnamed columns); pandas names those too.
            if len(row) > width and any(v is not None for v in row[width:]):
                last_width = max(last_width, max(i for i, v in enumerate(row) if v is not None) + 1)
            if all(v is None for v in row):
                blank_run.append(row)       # kept only if more data follows (pandas drops trailing blank rows)
                continue
            if blank_run:
                buf.extend(blank_run)
                blank_run = []
            buf.append(row)
            if len(buf) >= _STREAM_CHUNK:
                flush([tuple(r[:last_width]) + (None,) * (last_width - len(r)) for r in buf])
                buf = []
        if buf or not parts:
            flush([tuple(r[:last_width]) + (None,) * (last_width - len(r)) for r in buf])
    finally:
        wb.close()

    n = max_columns if max_columns else last_width
    parts = [p.reindex(columns=range(last_width)) for p in parts]
    df = pd.concat(parts, ignore_index=True) if len(parts) > 1 else parts[0]
    df.columns = _header_names(raw_header, last_width)
    if n < last_width:
        df = df.iloc[:, :n]
    return df


def _normalize_chosen(columns: Optional[dict[str, str]]) -> dict[str, str]:
    """{canonical field: header} as picked at upload -> {normalized header: canonical field}."""
    return {_normalize_col(header): canonical for canonical, header in (columns or {}).items()
            if header and str(header).strip()}


def _with_chosen(
    col_map: dict[str, str], patterns: list[tuple[str, str]], chosen: dict[str, str], headers: list,
) -> tuple[dict[str, str], list[tuple[str, str]]]:
    """
    The supplier's column map with the columns chosen at upload laid over it. A chosen column counts
    only in a file that has it (a job can combine files with different layouts), and there it is the
    only source of its field: the supplier's own entries for that field are left out.
    """
    present = {_normalize_col(str(h)) for h in headers}
    active = {norm: canonical for norm, canonical in chosen.items() if norm in present}
    if not active:
        return col_map, patterns
    taken = set(active.values())
    return ({**{k: v for k, v in col_map.items() if v not in taken}, **active},
            [(sub, canonical) for sub, canonical in patterns if canonical not in taken])


def _match_columns(
    headers: list, col_map: dict[str, str], patterns: list[tuple[str, str]],
) -> tuple[dict, set[str]]:
    """
    ({raw column: canonical field}, canonical fields found). Exact matches take priority; a raw
    column that isn't one falls back to "contains:" pattern rules (e.g. Labcorp's fee column name
    embeds the quarter/year and changes every file, so an exact-name map can't cover every period).
    """
    rename: dict = {}
    found: set[str] = set()
    for raw_col in headers:
        norm = _normalize_col(str(raw_col))
        if norm in col_map:
            rename[raw_col] = col_map[norm]
            found.add(col_map[norm])
            continue
        for substring, canonical in patterns:
            if canonical in found:
                continue
            if substring in norm:
                rename[raw_col] = canonical
                found.add(canonical)
                break
    return rename, found


def required_field_groups(found: set[str], fee_rate: object) -> list[list[str]]:
    """
    What a file still needs before it can be read, as groups of canonical fields: one field of each
    group is enough. The fee (or, for a supplier with a fee rate, the sales it is worked out from),
    and something that identifies the customer.
    """
    from .constants import CANONICAL_FEE_AMOUNT, CANONICAL_SALES_AMOUNT, REQUIRED_IDENTITY_FIELDS_ANY
    missing: list[list[str]] = []
    fee_fields = [CANONICAL_FEE_AMOUNT] + ([CANONICAL_SALES_AMOUNT] if fee_rate else [])
    if not any(f in found for f in fee_fields):
        missing.append(fee_fields)
    if not any(f in found for f in REQUIRED_IDENTITY_FIELDS_ANY):
        missing.append(list(REQUIRED_IDENTITY_FIELDS_ANY))
    return missing


@dataclass(frozen=True)
class ColumnCheck:
    """A file's column headers held against the supplier's column map, without reading its rows."""

    sheet: Optional[str]                    # the tab looked at (None: a CSV)
    sheets: list[str]                       # the workbook's visible tabs, in tab order
    header_row: int                         # 0-based row the headers are on
    headers: list[str]                      # the headers on that row, as written (blank cells left out)
    found: dict[str, str]                   # canonical field -> the header it is read from
    missing: list[list[str]]                # required_field_groups() not covered; empty: the file can be read
    not_in_file: list[str]                  # headers chosen at upload that this tab doesn't have


def check_columns(
    file_path: str,
    supplier_profile: dict,
    conn: object,
    sheet: Optional[str] = None,
    columns: Optional[dict[str, str]] = None,
) -> ColumnCheck:
    """
    Find a file's table like read_supplier_file_detailed does (tab, header row, column map, the
    columns chosen at upload) and say which required fields it has no column for. Only the top of
    the sheet is read. When no mapped column is anywhere on it, the headers are the row that looks
    most like a header row, so a person can match them by hand.

    Raises when the file cannot be opened, or when tabs tie (ValueError, as when reading).
    """
    supplier_id = supplier_profile["id"]
    header_row = supplier_profile.get("header_row") or 0
    col_map = load_supplier_column_map(conn, supplier_id)
    patterns = load_supplier_column_map_patterns(conn, supplier_id)
    monthly_rules = load_supplier_monthly_patterns(conn, supplier_id)
    chosen = _normalize_chosen(columns)

    sheets: list[str] = []
    if sheet and not _is_csv(file_path):
        sheet_name: Union[str, int] = sheet
        sheets = list_sheets(file_path)
    else:
        choice = choose_sheet(file_path, supplier_id, supplier_profile.get("sheet_name"), conn, chosen)
        if choice.ambiguous:
            raise ValueError(sheet_choice_message(choice.candidates))
        sheet_name, sheets = choice.sheet, choice.sheets

    rows = peek_rows(file_path, sheet_name)
    header_row = find_header_row(rows, header_row, {**col_map, **chosen}, patterns + monthly_rules,
                                 frozenset(chosen))

    def held(index: int) -> tuple[list[str], dict, set[str]]:
        raw = tuple(rows[index]) if index < len(rows) else ()
        width = len(raw)
        while width and (raw[width - 1] is None or not str(raw[width - 1]).strip()):
            width -= 1
        names = [n for n, v in zip(_header_names(raw, width), raw) if v is not None and str(v).strip()]
        rename, found = _match_columns(names, *_with_chosen(col_map, patterns, chosen, names))
        # A field read from one column per month is found too (shown as its first month's column).
        for field, month_cols in _monthly_columns([n for n in names if n not in rename], monthly_rules).items():
            if field not in found:
                found.add(field)
                rename[month_cols[0][0]] = field
        return names, rename, found

    headers, rename, found = held(header_row)
    if not found:
        guess = guess_header_row(rows)
        if guess is not None and guess != header_row:
            header_row = guess
            headers, rename, found = held(header_row)

    present = {_normalize_col(h) for h in headers}
    return ColumnCheck(
        sheet=None if _is_csv(file_path) else (sheet_name if isinstance(sheet_name, str) else None),
        sheets=sheets,
        header_row=header_row,
        headers=headers,
        found={canonical: str(raw) for raw, canonical in rename.items()},
        missing=required_field_groups(found, supplier_profile.get("fee_rate")),
        not_in_file=[header for header in (columns or {}).values()
                     if header and str(header).strip() and _normalize_col(header) not in present],
    )


def read_supplier_file(
    file_path: str,
    supplier_profile: dict,
    conn: object,
    sheet: Optional[str] = None,
    columns: Optional[dict[str, str]] = None,
) -> tuple[pd.DataFrame, list[str]]:
    """Like read_supplier_file_detailed, without the dropped rows or the source row column."""
    result = read_supplier_file_detailed(file_path, supplier_profile, conn, sheet, columns)
    return result.df.drop(columns=[SOURCE_ROW_COL]), result.warnings


def read_supplier_file_detailed(
    file_path: str,
    supplier_profile: dict,
    conn: object,
    sheet: Optional[str] = None,
    columns: Optional[dict[str, str]] = None,
) -> ReadResult:
    """
    Read a raw supplier file and return:
        (df_canonical, warnings)

    sheet: the tab to read, when a person chose it at upload. Otherwise the tab is found
           (choose_sheet); a workbook where several tabs fit equally is refused.
    columns: {canonical field: header} a person matched at upload, for a file whose headers the
             supplier's column map doesn't cover. Laid over the column map for this read only.

    df_canonical: DataFrame with canonical field names as columns.
                  Only canonical columns that exist in the file are present.
                  All original columns are also retained with prefix 'raw_'.
    warnings:     List of warning strings (missing optional columns, etc.)

    Raises ValueError if required canonical fields are missing.
    """
    path = Path(file_path)
    supplier_id = supplier_profile["id"]
    header_row = supplier_profile.get("header_row") or 0
    skip_col = supplier_profile.get("skip_rows_where_col_null")
    max_read_columns = supplier_profile.get("max_read_columns")

    warnings: list[str] = []
    col_map = load_supplier_column_map(conn, supplier_id)
    col_map_patterns = load_supplier_column_map_patterns(conn, supplier_id)
    monthly_rules = load_supplier_monthly_patterns(conn, supplier_id)
    chosen = _normalize_chosen(columns)

    if sheet and not _is_csv(file_path):
        sheet_name: Union[str, int] = sheet
        warnings.append(f"Read tab '{sheet}', chosen at upload.")
    else:
        choice = choose_sheet(file_path, supplier_id, supplier_profile.get("sheet_name"), conn, chosen)
        if choice.ambiguous:
            raise ValueError(sheet_choice_message(choice.candidates))
        sheet_name = choice.sheet
        if choice.note:
            warnings.append(choice.note)

    # The table may start lower than the supplier's header row setting (titles above it).
    if path.suffix.lower() in (".xlsx", ".xlsm", ".xls", ".csv"):
        try:
            top_rows = peek_rows(file_path, sheet_name)
        except Exception:
            top_rows = []      # unreadable: the read below reports why
        found_row = find_header_row(top_rows, header_row, {**col_map, **chosen},
                                    col_map_patterns + monthly_rules, frozenset(chosen))
        if found_row != header_row:
            warnings.append(
                f"Column headers found on row {found_row + 1} of the sheet, not row {header_row + 1} "
                f"(the supplier's header row setting); read from row {found_row + 1}."
            )
            header_row = found_row

    # Build read kwargs
    read_kwargs = dict(sheet_name=sheet_name, header=header_row, dtype=str)
    # max_read_columns is a hint to avoid reading 16K stray-fill columns,
    # but only applies if the file actually has that many columns — some
    # months the file is narrower (e.g. Carolon Ledger_1/2 vs Ledger_3).
    # We'll try with usecols first; if it fails, retry without.
    _usecols = None
    if max_read_columns:
        _usecols = range(0, int(max_read_columns))

    # Read the raw file
    suffix = path.suffix.lower()
    if suffix in (".xlsx", ".xls", ".xlsm"):
        try:
            if suffix == ".xls":
                kw = {**read_kwargs, "usecols": _usecols} if _usecols else read_kwargs
                try:
                    df = pd.read_excel(file_path, **kw)
                except ValueError as e:
                    if _usecols and "out-of-bounds" in str(e):
                        df = pd.read_excel(file_path, **read_kwargs)
                    else:
                        raise
            else:
                # A file narrower than max_read_columns just reads all of its columns.
                df = read_xlsx_streaming(file_path, sheet_name, header_row,
                                         int(max_read_columns) if max_read_columns else None)
        except Exception as e:
            raise ValueError(f"Cannot read Excel file: {e}") from e
    elif suffix == ".csv":
        try:
            df = pd.read_csv(file_path, header=header_row, dtype=str)
        except Exception as e:
            raise ValueError(f"Cannot read CSV file: {e}") from e
    else:
        raise ValueError(f"Unsupported file type: {suffix}")

    # Spreadsheet row number of each data row (header row + 1, 1-based)
    data_cols = list(df.columns)
    df[SOURCE_ROW_COL] = df.index + header_row + 2

    # Strip completely empty rows and columns
    df.dropna(how="all", subset=data_cols, inplace=True)
    df.dropna(axis=1, how="all", inplace=True)
    dropped = df.iloc[0:0]

    # Strip summary rows (e.g., Guerbet uses NaN JDE Number for totals)
    if skip_col:
        norm_skip = _normalize_col(skip_col)
        # Find the raw column that matches skip_col
        match_col = None
        for c in df.columns:
            if _normalize_col(str(c)) == norm_skip:
                match_col = c
                break
        if match_col:
            keep = df[match_col].notna() & (df[match_col].str.strip() != "")
            dropped = df[~keep].assign(**{DROP_REASON_COL: f"blank '{skip_col}'"})
            df = df[keep]

    # Map raw columns → canonical names: the supplier's column map, with the
    # columns matched at upload (if any) laid over it.
    col_map, col_map_patterns = _with_chosen(col_map, col_map_patterns, chosen, list(df.columns))
    rename, found_canonical = _match_columns(list(df.columns), col_map, col_map_patterns)
    for raw_col, canonical in rename.items():
        if _normalize_col(str(raw_col)) in chosen:
            warnings.append(f"Column '{raw_col}' read as {canonical}, matched at upload.")

    # Keep original columns with 'raw_' prefix, add canonical columns
    df_out = df.copy()
    df_out.rename(columns=rename, inplace=True)
    dropped = dropped.rename(columns=rename)

    # Amounts that come one column per month ("monthly:" rules). A field matched at upload is read
    # from that column instead. Until the rows are split (below, once the total rows are out), the
    # field holds the row's amount over all months: the file's own total column when it has one.
    matched_at_upload = {canonical for raw_col, canonical in rename.items() if _normalize_col(str(raw_col)) in chosen}
    monthly = _monthly_columns(
        [c for c in df.columns if c not in rename and c != SOURCE_ROW_COL],
        [(substring, canonical) for substring, canonical in monthly_rules if canonical not in matched_at_upload],
    )
    month_values: dict[str, pd.DataFrame] = {}
    month_totals: dict[str, object] = {}          # field -> the file's own all-months column, to check
    for canonical, month_cols in monthly.items():
        amounts = pd.DataFrame({raw_col: _numbers(df_out[raw_col]) for raw_col, _ in month_cols})
        # Two columns for one month are added up.
        month_values[canonical] = amounts.T.groupby([month for _, month in month_cols]).sum(min_count=1).T
        if canonical in found_canonical:
            month_totals[canonical] = next(raw_col for raw_col, c in rename.items() if c == canonical)
        else:
            df_out[canonical] = month_values[canonical].sum(axis=1, min_count=1)
            found_canonical.add(canonical)

    # If the file has no per-row fee column at all — only a per-row sales/
    # revenue figure plus a single flat rate stated on the supplier's own
    # ledger (e.g. Labcorp: "3% Admin. Fee due") — derive fee_amount from
    # sales_amount * fee_rate rather than requiring an explicit fee column.
    from .constants import CANONICAL_SALES_AMOUNT, CANONICAL_FEE_AMOUNT
    fee_rate = supplier_profile.get("fee_rate")
    fee_derived = bool(
        fee_rate and CANONICAL_FEE_AMOUNT not in found_canonical and CANONICAL_SALES_AMOUNT in found_canonical)
    if fee_derived:
        df_out[CANONICAL_FEE_AMOUNT] = pd.to_numeric(
            df_out[CANONICAL_SALES_AMOUNT].map(parse_amount, na_action="ignore"), errors="coerce"
        ) * float(fee_rate)
        found_canonical.add(CANONICAL_FEE_AMOUNT)
        warnings.append(
            f"fee_amount derived as sales_amount * {fee_rate} (no fee column in file)"
        )

    # Check required canonical fields
    from .constants import REQUIRED_CANONICAL_FIELDS, REQUIRED_IDENTITY_FIELDS_ANY
    missing_required = [f for f in REQUIRED_CANONICAL_FIELDS if f not in found_canonical]
    if not any(f in found_canonical for f in REQUIRED_IDENTITY_FIELDS_ANY):
        missing_required.append(
            f"one of {REQUIRED_IDENTITY_FIELDS_ANY} (customer identity)"
        )
    if (CANONICAL_FEE_AMOUNT in missing_required and CANONICAL_SALES_AMOUNT in found_canonical
            and len(missing_required) == 1):
        raise ValueError(
            "The file has a sales column but no fee column, and the supplier has no fee rate. Set the "
            "supplier's fee rate (Admin > Suppliers, e.g. 0.03 for 3%) so the fee is worked out from sales, "
            f"or map the file's fee column. File columns: {[c for c in df.columns if c != SOURCE_ROW_COL]}"
        )
    if missing_required:
        raise ValueError(
            f"Required columns not found in file. Missing canonical fields: {missing_required}. "
            f"File columns: {list(df.columns)}"
        )

    # Warn about unmapped columns
    monthly_raw = {raw_col for month_cols in monthly.values() for raw_col, _ in month_cols}
    unmapped = [c for c in df.columns
                if c not in rename and c not in monthly_raw and c != SOURCE_ROW_COL
                and _normalize_col(str(c)) not in col_map]
    if unmapped:
        warnings.append(f"Unmapped columns (will be ignored): {unmapped}")

    # A file with one amount by month and the other as a single figure can't be split: there is no
    # telling which month the single figure belongs to.
    if month_values:
        for canonical in (CANONICAL_SALES_AMOUNT, CANONICAL_FEE_AMOUNT):
            derived = canonical == CANONICAL_FEE_AMOUNT and fee_derived
            if canonical in found_canonical and canonical not in month_values and not derived:
                by_month = ", ".join(sorted(month_values))
                raise ValueError(
                    f"The file has {by_month} in one column per month but {canonical} in a single column, so "
                    f"its rows can't be split by month. Add a 'monthly:' column map rule for the {canonical} "
                    f"columns too, or remove the one for {by_month} (Admin > Column Maps)."
                )

    # Totals, subtotals and notes the supplier's blank column didn't catch.
    totals = find_total_rows(df_out, SOURCE_ROW_COL)
    if totals.drop.any():
        found = df_out[totals.drop].assign(**{DROP_REASON_COL: totals.reasons})
        dropped = pd.concat([dropped, found]).sort_values(SOURCE_ROW_COL)
        df_out = df_out[~totals.drop]

    if month_values:
        month_values = {canonical: frame.loc[df_out.index] for canonical, frame in month_values.items()}
        for canonical, total_col in month_totals.items():
            gap = (_numbers(df_out[canonical]).fillna(0) - month_values[canonical].sum(axis=1)).abs()
            if (gap > 0.005).any():
                first = df_out.loc[gap.idxmax(), SOURCE_ROW_COL]
                warnings.append(
                    f"On {int((gap > 0.005).sum())} row(s) the monthly columns don't add up to '{total_col}' "
                    f"(by up to {gap.max():,.2f}, on sheet row {first}). The monthly amounts were used."
                )
        file_rows = len(df_out)
        df_out = _split_by_month(df_out, month_values, float(fee_rate) if fee_derived else None)
        months = sorted({m for frame in month_values.values() for m in frame.columns})
        warnings.append(
            f"Split into one row per month ({', '.join(_month_label(m) for m in months)}) from the file's monthly "
            f"columns: {file_rows:,} file row(s) became {len(df_out):,}. A month with no amount is a 0.00 row."
        )

    df_out.reset_index(drop=True, inplace=True)
    return ReadResult(df_out, warnings, dropped.reset_index(drop=True), totals.checks)


# Leading words that qualify which party a header is about ("Account City",
# "Ship-To State", "Member Name"); headers are also scored without them.
_HEADER_QUALIFIERS = re.compile(r"^(account|facility|member|customer|ship to|billing|bill to|report|payer|payor)\s+")
# Headers holding a rate rather than money are never suggested as an amount.
_RATE_HEADER = re.compile(r"\b(rate|pct|percent)\b|%")


def _normalize_header(name: str) -> str:
    """Like _normalize_col, but also splits CamelCase and treats _ - / . as spaces:
    'InvoiceDate' -> 'invoice date', 'Facility_Zip_Code' -> 'facility zip code'."""
    spaced = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", str(name))
    return _normalize_col(re.sub(r"[_\-/.]+", " ", spaced))


def _header_variants(header: str, supplier_name: str) -> set[str]:
    """The header as written, without the supplier's own name ('Medline Account #'
    -> 'account #'), and without a leading qualifier ('Account City' -> 'city')."""
    variants = {_normalize_header(header)}
    supplier_words = set(_normalize_header(supplier_name).split()) if supplier_name else set()
    if supplier_words:
        kept = [w for w in _normalize_header(header).split() if w not in supplier_words]
        if kept:
            variants.add(" ".join(kept))
    for v in list(variants):
        stripped = _HEADER_QUALIFIERS.sub("", v)
        if stripped and stripped != v:
            variants.add(stripped)
    return variants


def infer_column_map(
    df: pd.DataFrame,
    supplier_profile_id: int,
    conn: object,
) -> dict[str, str]:
    """
    Attempt to auto-infer a column mapping for a new supplier's file
    by fuzzy-matching column names against known canonical field names.

    Returns a dict of {source_column: suggested_canonical_field} for UI review.
    This is used in the Admin / onboarding workflow to pre-populate the mapping.
    """
    from thefuzz import fuzz
    from .constants import (
        CANONICAL_CUSTOMER_NAME, CANONICAL_JDE_NUMBER, CANONICAL_PROCESS_DATE,
        CANONICAL_CITY, CANONICAL_STATE, CANONICAL_ZIP, CANONICAL_ADDRESS,
        CANONICAL_SALES_AMOUNT, CANONICAL_FEE_AMOUNT, CANONICAL_PRODUCT_LINE,
        CANONICAL_CONTRACT_NUMBER, CANONICAL_ENTITY_CODE_HINT,
    )

    HINTS: dict[str, list[str]] = {
        CANONICAL_CUSTOMER_NAME: ["customer", "customer name", "customer_name", "name", "account", "facility",
                                  "account name", "facility name", "member name"],
        CANONICAL_JDE_NUMBER:    ["jde", "jde customer", "jde number", "jde customer number", "customer number", "customer id",
                                  "account #", "account number", "customer #"],
        CANONICAL_PROCESS_DATE:  ["process date", "process_date", "date", "transaction date", "period",
                                  "invoice date", "sale date", "earned period"],
        CANONICAL_CITY:          ["city", "billing city"],
        CANONICAL_STATE:         ["state", "st", "billing state", "province"],
        CANONICAL_ZIP:           ["zip", "zip code", "postal", "postal code"],
        CANONICAL_ADDRESS:       ["address", "address line", "street"],
        CANONICAL_SALES_AMOUNT:  ["rebate", "rebate sales", "net sales", "sales", "volume", "rebate net sales",
                                  "extended price", "extended price amount", "total sales dollars", "sales volume",
                                  "extension", "extended sales"],
        CANONICAL_FEE_AMOUNT:    ["fee", "admin fee", "revenue", "amount", "rebate amount",
                                  "fee amount", "gpo fee amount", "admin fee amount", "administration fee amount"],
        CANONICAL_PRODUCT_LINE:  ["product", "product line", "product line desc", "category",
                                  "product division", "product division code"],
        CANONICAL_CONTRACT_NUMBER: ["contract", "contract number", "contract id"],
        CANONICAL_ENTITY_CODE_HINT: ["premier entity code", "entity code", "pec", "gpo id", "gpo member number"],
    }
    amount_fields = {CANONICAL_SALES_AMOUNT, CANONICAL_FEE_AMOUNT}

    supplier_name = ""
    if conn is not None:
        row = conn.execute("SELECT name FROM supplier_profile WHERE id = ?", (supplier_profile_id,)).fetchone()
        supplier_name = row["name"] if row else ""

    # Score every (column, field) pair, then hand out the best pairs first, so a
    # column only gets a field no other column fits better (otherwise "GPO Fee
    # Rate", which comes first, would take fee_amount from "GPO Fee Amount").
    scored: list[tuple[int, int, str, str]] = []
    for position, raw_col in enumerate(df.columns):
        variants = _header_variants(str(raw_col), supplier_name)
        is_rate = bool(_RATE_HEADER.search(_normalize_header(str(raw_col))))
        for canonical, hint_list in HINTS.items():
            if is_rate and canonical in amount_fields:
                continue
            score = max(fuzz.ratio(v, hint) for v in variants for hint in hint_list)
            if score >= 70:
                scored.append((score, -position, str(raw_col), canonical))

    suggestions: dict[str, str] = {}
    for _, _, col, canonical in sorted(scored, reverse=True):
        if col not in suggestions and canonical not in suggestions.values():
            suggestions[col] = canonical

    # Keep the file's column order.
    order = {str(c): i for i, c in enumerate(df.columns)}
    return dict(sorted(suggestions.items(), key=lambda kv: order[kv[0]]))


def infer_column_map_from_file(
    file_path: str, supplier_profile_id: int, conn: object, sheet_name: Optional[str] = None,
) -> tuple[dict[str, str], int]:
    """
    infer_column_map for a sample file whose header row and tab aren't known: every one of the
    first HEADER_SCAN_ROWS rows of every visible tab is tried as the header and the one with the
    most recognised columns wins (the first of them on a tie). Only the tab called *sheet_name*
    is tried when the file has one.

    Returns (suggestions, 0-based header row).
    """
    if _is_csv(file_path):
        grids = [peek_rows(file_path)]
    else:
        tabs = workbook_tabs(file_path)
        configured = _find_tab([n for n, _ in tabs], sheet_name) if sheet_name else None
        names = [configured] if configured else ([n for n, visible in tabs if visible] or [n for n, _ in tabs])
        grids = list(_peek_tabs(file_path, names).values())
    best: tuple[dict[str, str], int] = ({}, 0)
    for rows in grids:
        for index, row in enumerate(rows):
            # Only text cells can be headers; a row of amounts or dates suggests nothing.
            headers = [str(c) for c in row if isinstance(c, str) and c.strip()]
            if not headers:
                continue
            suggestions = infer_column_map(pd.DataFrame(columns=list(dict.fromkeys(headers))),
                                           supplier_profile_id, conn)
            if len(suggestions) > len(best[0]):
                best = (suggestions, index)
    return best
