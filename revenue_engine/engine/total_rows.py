"""
Find summary rows (totals, subtotals, notes) in a file as read, so they are
left out of the input instead of reaching member matching as customers.

Works on the reader's frame after columns are mapped to canonical names.
A row's customer details are the identity columns below; its amounts are
sales_amount and fee_amount. A row is set aside when:

  - labeled total: some left-hand or customer-details cell is a total label
    ("Total", "Grand Total", "Subtotal", "Totals:", "Acme Total", "Total for
    Acme") and the customer details are otherwise blank. A customer named
    "Total Care Clinic" is not a label.
  - total: the customer details are blank and every amount it has equals the
    sum of the rows above it (since the previous total, or since the top).
  - no customer details or amounts: nothing to match and no money (notes,
    "Report generated ..." footers).

A row with blank customer details and an amount that adds up to nothing is
kept: it may be real money, and the processor makes it an exception (never a
review item). Each total found is also checked against the rows above it
(TotalCheck), so a labeled total that doesn't add up is reported.
"""

import re
from dataclasses import dataclass
from typing import Optional

import numpy as np
import pandas as pd
from pandas.api.types import is_numeric_dtype

from .constants import (
    CANONICAL_ACCOUNT_ID_HINT, CANONICAL_ADDRESS, CANONICAL_CITY, CANONICAL_CUSTOMER_NAME,
    CANONICAL_ENTITY_CODE_HINT, CANONICAL_FEE_AMOUNT, CANONICAL_JDE_NUMBER, CANONICAL_SALES_AMOUNT,
    CANONICAL_STATE, CANONICAL_ZIP,
)
from .normalizer import parse_amount

IDENTITY_COLUMNS = (
    CANONICAL_CUSTOMER_NAME, CANONICAL_JDE_NUMBER, CANONICAL_ENTITY_CODE_HINT, CANONICAL_ACCOUNT_ID_HINT,
    CANONICAL_ADDRESS, CANONICAL_CITY, CANONICAL_STATE, CANONICAL_ZIP,
)
AMOUNT_COLUMNS = (CANONICAL_SALES_AMOUNT, CANONICAL_FEE_AMOUNT)
AMOUNT_LABELS = {CANONICAL_SALES_AMOUNT: "volume", CANONICAL_FEE_AMOUNT: "revenue"}

DROP_LABELED_TOTAL = "labeled total row"
DROP_SUM_TOTAL = "total row (equals the rows above)"
DROP_NO_CONTENT = "no customer details or amounts"

# How many columns from the left are searched for a total label, besides the customer-details columns.
_LEFT_COLUMNS = 5

# "Total", "Grand Total", "Sub-Total", "TOTALS:", "Acme Total", "Total for Acme"; not "Total Care Clinic".
_TOTAL_LABEL = re.compile(
    r"^(?:(?:grand|sub|report|overall)[\s-]*)?totals?\s*:?$"
    r"|\btotals?\s*:?$"
    r"|^(?:(?:grand|sub)[\s-]*)?totals?\s+(?:for|of)\b",
    re.IGNORECASE,
)


def is_total_label(value) -> bool:
    return isinstance(value, str) and bool(_TOTAL_LABEL.search(value.strip()))


@dataclass(frozen=True)
class TotalCheck:
    """A total row found in the file, against the rows above it."""
    source_row: Optional[int]      # spreadsheet row
    label: Optional[str]           # its total label, if it has one
    amounts: dict[str, float]      # canonical amount column -> the row's value
    rows_sum: dict[str, float]     # the same columns summed over the rows above (since the top of the file)
    row_count: int                 # rows in that sum
    matches: bool                  # every amount equals the rows above (since the previous total or the top)


@dataclass
class TotalRows:
    drop: pd.Series                # bool per row of the frame: set aside
    reasons: pd.Series             # DROP_* per set-aside row (indexed like the frame)
    checks: list[TotalCheck]


def _blank(col: pd.Series) -> pd.Series:
    if not is_numeric_dtype(col):
        return col.isna() | (col.astype(str).str.strip() == "")
    return col.isna()


def _amounts(col: pd.Series) -> np.ndarray:
    """The column as floats; blank or not a number -> NaN."""
    return pd.to_numeric(col.map(parse_amount, na_action="ignore"), errors="coerce").to_numpy(dtype=float)


def _close(a: float, b: float) -> bool:
    return abs(a - b) <= 0.01 + 1e-6 * abs(b)


def find_total_rows(df: pd.DataFrame, source_row_col: Optional[str] = None) -> TotalRows:
    """The summary rows in *df* (canonical columns). See the module docstring."""
    n = len(df)
    drop = pd.Series(False, index=df.index)
    reasons = pd.Series("", index=df.index, dtype=object)
    ident_cols = [c for c in IDENTITY_COLUMNS if c in df.columns]
    amount_cols = [c for c in AMOUNT_COLUMNS if c in df.columns]
    if not n or not ident_cols or not amount_cols:
        return TotalRows(drop, reasons[drop], [])

    filled = np.zeros(n, dtype=int)
    for c in ident_cols:
        filled += (~_blank(df[c])).to_numpy()
    no_identity = filled == 0

    # Label search only where the label could be the one filled customer-details cell (cheap on big files).
    content_cols = [c for c in df.columns if c != source_row_col and not str(c).startswith("__")]
    label_cols = list(dict.fromkeys(ident_cols + content_cols[:_LEFT_COLUMNS]))
    labels = pd.Series(None, index=df.index, dtype=object)
    few = filled <= 1
    if few.any():
        sub = df.loc[few, label_cols]
        for c in label_cols:
            col = sub[c]
            if is_numeric_dtype(col):
                continue
            hit = col.astype(str).str.strip().str.contains(_TOTAL_LABEL, na=False) & col.notna()
            hit = hit & labels.loc[hit.index].isna()
            labels.loc[hit[hit].index] = col[hit].astype(str).str.strip()
        # The label's own cell may be a customer-details cell; any other filled one means a real customer.
        label_in_ident = np.zeros(n, dtype=int)
        for c in ident_cols:
            label_in_ident[few] += sub[c].map(is_total_label).to_numpy(dtype=bool)
        labeled = labels.notna().to_numpy() & (filled - label_in_ident == 0)
    else:
        labeled = np.zeros(n, dtype=bool)

    candidates = np.flatnonzero(no_identity | labeled)
    if not len(candidates):
        return TotalRows(drop, reasons[drop], [])

    values = {c: _amounts(df[c]) for c in amount_cols}
    has_amount = np.zeros(n, dtype=bool)
    for v in values.values():
        has_amount |= ~np.isnan(v)

    # Running sums over the rows that are not candidates; candidates kept as data are added as they are reached.
    is_candidate = np.zeros(n, dtype=bool)
    is_candidate[candidates] = True
    detail = ~is_candidate
    cum = {c: np.concatenate(([0.0], np.cumsum(np.where(detail, np.nan_to_num(v), 0.0)))) for c, v in values.items()}
    cum_rows = np.concatenate(([0], np.cumsum(detail)))
    extra = {c: 0.0 for c in amount_cols}       # candidates kept as data, above the current row
    extra_rows = 0
    last = ({c: 0.0 for c in amount_cols}, 0)   # sums and row count at the previous total
    source_rows = df[source_row_col].to_numpy() if source_row_col in df.columns else None
    checks: list[TotalCheck] = []

    for p in candidates:
        idx = df.index[p]
        if not has_amount[p]:
            drop[idx], reasons[idx] = True, (DROP_LABELED_TOTAL if labeled[p] else DROP_NO_CONTENT)
            continue
        since_top = {c: cum[c][p] + extra[c] for c in amount_cols}
        rows_above = int(cum_rows[p]) + extra_rows
        own = {c: float(values[c][p]) for c in amount_cols if not np.isnan(values[c][p])}
        matches = False
        for base, base_rows in ((last[0], last[1]), ({c: 0.0 for c in amount_cols}, 0)):
            if rows_above - base_rows > 0 and all(_close(v, since_top[c] - base[c]) for c, v in own.items()):
                matches = True
                break
        if labeled[p] or matches:
            drop[idx] = True
            reasons[idx] = DROP_LABELED_TOTAL if labeled[p] else DROP_SUM_TOTAL
            checks.append(TotalCheck(
                source_row=int(source_rows[p]) if source_rows is not None else None,
                label=labels.iloc[p] if labeled[p] else None,
                amounts=own, rows_sum={c: since_top[c] for c in own}, row_count=rows_above, matches=matches,
            ))
            last = (since_top, rows_above)
        else:
            for c, v in own.items():
                extra[c] += v
            extra_rows += 1
    return TotalRows(drop, reasons[drop], checks)
