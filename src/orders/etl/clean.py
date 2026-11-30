"""Pure cleaning functions for the raw orders CSV.

`clean()` never silently drops data: every row is either returned in the clean
frame or in the rejected frame with a reason. Exact duplicates are the only
rows removed without a rejection record (they carry no new information), and
they are still counted in the report.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

import pandas as pd

VALID_STATUSES = {"completed", "pending", "cancelled", "refunded"}

# Order matters: ISO first; slash/dash numeric dates are read as day-first (dd/mm),
# which is the documented convention of the (Spanish) source system.
DATE_FORMATS = ["%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%b %d %Y", "%d %b %Y"]

# canonical (ISO code, display name); keys are normalized (lowercase, no accents)
COUNTRY_ALIASES: dict[str, tuple[str, str]] = {}
_COUNTRIES = {
    ("ES", "España"): ["espana", "spain", "es"],
    ("MX", "México"): ["mexico", "mx"],
    ("AR", "Argentina"): ["argentina", "ar"],
    ("CO", "Colombia"): ["colombia", "co"],
    ("CL", "Chile"): ["chile", "cl"],
    ("FR", "Francia"): ["francia", "france", "fr"],
    ("PT", "Portugal"): ["portugal", "pt"],
}
for _canonical, _aliases in _COUNTRIES.items():
    for _alias in _aliases:
        COUNTRY_ALIASES[_alias] = _canonical


def _strip_accents(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


def parse_date(value: object) -> date | None:
    """Parse a date in any of the accepted formats; None if empty or invalid."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    text = str(value).strip()
    if not text:
        return None
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def parse_amount(value: object) -> Decimal | None:
    """Parse a non-negative amount with 2 decimals; None if empty, invalid or negative."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        amount = Decimal(text)
    except InvalidOperation:
        return None
    if not amount.is_finite() or amount < 0:
        return None
    return amount.quantize(Decimal("0.01"))


def normalize_country(value: object) -> tuple[str, str] | None:
    """Map a dirty country spelling to (ISO code, canonical name)."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    key = _strip_accents(str(value)).strip().lower()
    return COUNTRY_ALIASES.get(key)


@dataclass
class CleanReport:
    input_rows: int = 0
    exact_duplicates: int = 0
    clean_rows: int = 0
    rejected: dict[str, int] = field(default_factory=dict)


def clean(raw: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame, CleanReport]:
    """Clean raw orders.

    `raw` has the CSV columns as strings plus `source_row` (1-based CSV line number).
    Returns (clean_df, rejected_df[source_row, reason], report).
    """
    report = CleanReport(input_rows=len(raw))
    data_cols = [c for c in raw.columns if c != "source_row"]

    # 1. exact duplicates: keep first occurrence
    dup_mask = raw.duplicated(subset=data_cols, keep="first")
    report.exact_duplicates = int(dup_mask.sum())
    df = raw.loc[~dup_mask].copy()

    # 2. row-level parsing; the first failing rule is the rejection reason
    rejected: list[dict[str, object]] = []
    clean_rows: list[dict[str, object]] = []
    seen_ids: set[str] = set()
    for row in df.itertuples(index=False):
        order_id = str(row.order_id).strip() if pd.notna(row.order_id) else ""
        order_date = parse_date(row.order_date)
        amount = parse_amount(row.amount)
        country = normalize_country(row.country)
        status = str(row.status).strip().lower() if pd.notna(row.status) else ""
        customer = str(row.customer).strip() if pd.notna(row.customer) else ""
        product = str(row.product).strip() if pd.notna(row.product) else ""

        if not order_id:
            reason = "missing_order_id"
        elif order_id in seen_ids:
            reason = "duplicate_order_id"
        elif order_date is None:
            reason = "invalid_date"
        elif amount is None:
            reason = "missing_or_invalid_amount"
        elif country is None:
            reason = "unknown_country"
        elif status not in VALID_STATUSES:
            reason = "invalid_status"
        elif not customer or not product:
            reason = "missing_customer_or_product"
        else:
            reason = None

        if order_id:
            seen_ids.add(order_id)
        if reason:
            rejected.append({"source_row": row.source_row, "reason": reason})
            continue
        clean_rows.append(
            {
                "order_id": order_id,
                "order_date": order_date,
                "customer": customer,
                "country_code": country[0],
                "country_name": country[1],
                "product": product,
                "amount": amount,
                "status": status,
                "source_row": row.source_row,
            }
        )

    clean_df = pd.DataFrame(
        clean_rows,
        columns=[
            "order_id",
            "order_date",
            "customer",
            "country_code",
            "country_name",
            "product",
            "amount",
            "status",
            "source_row",
        ],
    )
    rejected_df = pd.DataFrame(rejected, columns=["source_row", "reason"])
    report.clean_rows = len(clean_df)
    report.rejected = rejected_df["reason"].value_counts().to_dict() if rejected else {}
    return clean_df, rejected_df, report
