"""Supplier column mappings (supplier_column_map) and auto-inference from a sample file."""

from pathlib import Path

from engine.db import execute_insert_or_replace
from engine.file_reader import MONTHLY_FIELDS, infer_column_map_from_file
from models.column_maps import ColumnMapping, ColumnMappingInput, InferredMapping, InferredMappingInput

from .errors import InvalidInputError
from .rows import row_dict, rows_dicts
from .suppliers import get_supplier

_UPSERT = """
    INSERT OR REPLACE INTO supplier_column_map
        (supplier_profile_id, source_column, canonical_field, is_required)
    VALUES (?, ?, ?, ?)
"""


def list_mappings(conn, supplier_id: int) -> list[ColumnMapping]:
    get_supplier(conn, supplier_id)
    rows = conn.execute(
        "SELECT * FROM supplier_column_map WHERE supplier_profile_id = ? ORDER BY source_column",
        (supplier_id,),
    ).fetchall()
    return [ColumnMapping.model_validate(r) for r in rows_dicts(rows)]


def save_mapping(conn, supplier_id: int, data: ColumnMappingInput) -> ColumnMapping:
    """Create or replace the mapping for data.source_column."""
    get_supplier(conn, supplier_id)
    if data.source_column.strip().lower().startswith("monthly:") and data.canonical_field not in MONTHLY_FIELDS:
        raise InvalidInputError(
            "A 'monthly:' rule reads an amount from one column per month, so it can only fill "
            f"{' or '.join(MONTHLY_FIELDS)}.")
    execute_insert_or_replace(
        conn, _UPSERT, (supplier_id, data.source_column, data.canonical_field, int(data.is_required)),
    )
    conn.commit()
    return _get_by_source(conn, supplier_id, data.source_column)


def save_inferred_mappings(conn, supplier_id: int, mappings: list[InferredMappingInput]) -> list[ColumnMapping]:
    """Save a reviewed set of inferred mappings, all as optional (is_required = 0)."""
    get_supplier(conn, supplier_id)
    for m in mappings:
        execute_insert_or_replace(conn, _UPSERT, (supplier_id, m.source_column, m.canonical_field, 0))
    conn.commit()
    return list_mappings(conn, supplier_id)


def remember_columns(conn, supplier_id: int, columns: dict[str, str]) -> None:
    """Add {canonical field: header} matched at upload to the supplier's column map. Not committed."""
    for canonical, header in columns.items():
        execute_insert_or_replace(conn, _UPSERT, (supplier_id, header, canonical, 0))


def infer_from_sample(conn, supplier_id: int, file_path: str) -> list[InferredMapping]:
    """Suggest mappings from the header row of a sample file, whichever tab and row it is on. Nothing is saved."""
    supplier = get_supplier(conn, supplier_id)
    suffix = Path(file_path).suffix.lower()
    if suffix not in (".xlsx", ".xls", ".xlsm", ".csv"):
        raise InvalidInputError(f"Unsupported sample file type '{suffix}'.")
    try:
        # The header row is looked for: report-style sheets have titles above the table, and the
        # table is not always on the first tab.
        suggestions, _ = infer_column_map_from_file(file_path, supplier_id, conn, supplier.sheet_name)
    except Exception as e:
        raise InvalidInputError(f"Could not read the sample file: {e}") from e
    return [InferredMapping(source_column=src, canonical_field=canon) for src, canon in suggestions.items()]


def _get_by_source(conn, supplier_id: int, source_column: str) -> ColumnMapping:
    row = conn.execute(
        "SELECT * FROM supplier_column_map WHERE supplier_profile_id = ? AND source_column = ?",
        (supplier_id, source_column),
    ).fetchone()
    return ColumnMapping.model_validate(row_dict(row))
