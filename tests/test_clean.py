import json
import subprocess
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

import pandas as pd
import pytest

from orders.etl.clean import clean, normalize_country, parse_amount, parse_date

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2025-03-14", date(2025, 3, 14)),
        ("14/03/2025", date(2025, 3, 14)),
        ("14-03-2025", date(2025, 3, 14)),
        ("Mar 14 2025", date(2025, 3, 14)),
        ("03/04/2025", date(2025, 4, 3)),  # ambiguous -> day-first by convention
        (" 2025-03-14 ", date(2025, 3, 14)),
        ("2025-13-45", None),
        ("31/02/2025", None),
        ("N/A", None),
        ("", None),
        (None, None),
        (float("nan"), None),
    ],
)
def test_parse_date(raw, expected):
    assert parse_date(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("107.10", Decimal("107.10")),
        ("99", Decimal("99.00")),
        ("", None),
        (" ", None),
        (None, None),
        ("abc", None),
        ("-5.00", None),
        ("NaN", None),
    ],
)
def test_parse_amount(raw, expected):
    assert parse_amount(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("España", ("ES", "España")),
        (" España ", ("ES", "España")),
        ("ESPAÑA", ("ES", "España")),
        ("spain", ("ES", "España")),
        ("ES", ("ES", "España")),
        (" MÉXICO", ("MX", "México")),
        ("france", ("FR", "Francia")),
        ("Atlantis", None),
    ],
)
def test_normalize_country(raw, expected):
    assert normalize_country(raw) == expected


def _frame(rows):
    df = pd.DataFrame(
        rows,
        columns=["order_id", "order_date", "customer", "country", "product", "amount", "status"],
    )
    df.insert(0, "source_row", range(2, len(df) + 2))
    return df


def test_clean_handles_duplicates_dates_and_amounts():
    raw = _frame(
        [
            ["ORD-1", "2025-03-01", "Ana", "spain", "SSD", "10.00", "completed"],
            ["ORD-1", "2025-03-01", "Ana", "spain", "SSD", "10.00", "completed"],  # exact dup
            ["ORD-1", "2025-03-02", "Ana", "spain", "SSD", "99.00", "pending"],  # id conflict
            ["ORD-2", "15/03/2025", "Luis", "MX", "Hub", "5.50", "COMPLETED"],
            ["ORD-3", "2025-13-45", "Eva", "ES", "Hub", "5.00", "completed"],  # bad date
            ["ORD-4", "2025-03-03", "Eva", "ES", "Hub", "", "completed"],  # empty amount
        ]
    )
    clean_df, rejected_df, report = clean(raw)

    assert list(clean_df["order_id"]) == ["ORD-1", "ORD-2"]
    first = clean_df.iloc[0]
    assert first["amount"] == Decimal("10.00")  # first occurrence kept, not the conflict
    assert first["country_code"] == "ES"
    second = clean_df.iloc[1]
    assert second["order_date"] == date(2025, 3, 15)
    assert second["status"] == "completed"

    assert report.exact_duplicates == 1
    assert dict(zip(rejected_df["source_row"], rejected_df["reason"], strict=True)) == {
        4: "duplicate_order_id",
        6: "invalid_date",
        7: "missing_or_invalid_amount",
    }
    # every input row is accounted for
    assert report.clean_rows + len(rejected_df) + report.exact_duplicates == report.input_rows


def test_clean_matches_generator_manifest(tmp_path):
    """End-to-end: cleaning finds exactly the errors the generator injected."""
    out = tmp_path / "raw_orders.csv"
    subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "generate_data.py"), "--out", str(out)],
        check=True,
        capture_output=True,
    )
    manifest = json.loads((tmp_path / "injection_manifest.json").read_text())
    raw = pd.read_csv(out, dtype=str, keep_default_na=False)
    raw.insert(0, "source_row", range(2, len(raw) + 2))

    clean_df, _, report = clean(raw)

    assert report.exact_duplicates == manifest["exact_duplicates"]
    assert report.rejected == {
        "duplicate_order_id": manifest["duplicate_order_id"],
        "invalid_date": manifest["invalid_date"],
        "missing_or_invalid_amount": manifest["missing_amount"],
    }
    assert len(clean_df) == manifest["expected_clean_rows"]
    assert clean_df["order_id"].is_unique
