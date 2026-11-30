"""Load the raw CSV into PostgreSQL: raw_orders -> clean -> orders / rejected_orders -> views.

Usage: uv run python -m orders.etl.load [--csv data/raw_orders.csv]

Everything runs in a single transaction: either the whole rebuild succeeds or
the database is left untouched.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pandas as pd
import psycopg

from orders.config import get_settings
from orders.etl.clean import CleanReport, clean

ROOT = Path(__file__).resolve().parents[3]
SQL_DIR = ROOT / "sql"
RAW_COLUMNS = ["order_id", "order_date", "customer", "country", "product", "amount", "status"]


def read_raw_csv(path: Path) -> pd.DataFrame:
    # Everything as string, no NA inference: cleaning decides what is missing.
    raw = pd.read_csv(path, dtype=str, keep_default_na=False)
    missing = set(RAW_COLUMNS) - set(raw.columns)
    if missing:
        raise ValueError(f"CSV is missing columns: {sorted(missing)}")
    raw = raw[RAW_COLUMNS]
    raw.insert(0, "source_row", range(2, len(raw) + 2))  # header is line 1
    return raw


def load(csv_path: Path, database_url: str) -> CleanReport:
    raw = read_raw_csv(csv_path)
    clean_df, rejected_df, report = clean(raw)

    with psycopg.connect(database_url) as conn, conn.cursor() as cur:
        cur.execute((SQL_DIR / "01_schema.sql").read_text())
        cur.executemany(
            "INSERT INTO raw_orders (source_row, order_id, order_date, customer, country,"
            " product, amount, status) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            raw.itertuples(index=False, name=None),
        )
        cur.executemany(
            "INSERT INTO orders (order_id, order_date, customer, country_code, country_name,"
            " product, amount, status, source_row) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            clean_df.itertuples(index=False, name=None),
        )
        cur.executemany(
            "INSERT INTO rejected_orders (source_row, reason) VALUES (%s, %s)",
            rejected_df.itertuples(index=False, name=None),
        )
        cur.execute((SQL_DIR / "02_views.sql").read_text())
        cur.execute((SQL_DIR / "03_reader_role.sql").read_text())
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv", type=Path, default=ROOT / "data" / "raw_orders.csv")
    args = parser.parse_args()

    report = load(args.csv, get_settings().database_url)
    print(f"Input rows:        {report.input_rows}")
    print(f"Exact duplicates:  {report.exact_duplicates} (dropped)")
    print(f"Rejected:          {sum(report.rejected.values())} {report.rejected}")
    print(f"Loaded into orders: {report.clean_rows}")

    manifest_path = args.csv.with_name("injection_manifest.json")
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text())
        ok = report.clean_rows == manifest["expected_clean_rows"]
        print(f"Matches generator manifest: {'yes' if ok else 'NO'}")


if __name__ == "__main__":
    main()
