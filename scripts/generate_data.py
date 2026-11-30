"""Generate a synthetic, intentionally dirty orders CSV.

Realistic base data first (fixed customer->country, long-tailed lognormal spend, seasonality),
then known errors are injected on disjoint rows so the cleaning step can be checked
against an exact manifest of what was injected.

Usage: uv run python scripts/generate_data.py --rows 1200 --seed 42
"""

from __future__ import annotations

import argparse
import csv
import json
import random
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / "data"

# country name -> (weight, dirty spellings seen in the source system)
COUNTRIES: dict[str, tuple[float, list[str]]] = {
    "España": (0.35, ["spain", "ES", " España ", "ESPAÑA", "Espana"]),
    "México": (0.18, ["mexico", "MX", "Mexico", " MÉXICO"]),
    "Argentina": (0.12, ["argentina", "AR", " Argentina"]),
    "Colombia": (0.12, ["colombia", "CO", "COLOMBIA"]),
    "Chile": (0.09, ["chile", "CL", "CHILE "]),
    "Francia": (0.08, ["france", "FR", "Francia "]),
    "Portugal": (0.06, ["portugal", "PT", "PORTUGAL"]),
}

PRODUCTS: dict[str, float] = {
    "Portátil Pro 14": 1299.0,
    "Portátil Air 13": 899.0,
    "Monitor 27 4K": 349.0,
    "Monitor 24 FHD": 149.0,
    "Teclado mecánico": 89.0,
    "Ratón inalámbrico": 29.0,
    "Auriculares BT": 119.0,
    "Webcam HD": 59.0,
    "Docking USB-C": 179.0,
    "SSD 1TB": 99.0,
    "Disco externo 2TB": 79.0,
    "Tablet 11": 499.0,
    "Smartphone X": 799.0,
    "Cargador 65W": 39.0,
    "Silla ergonómica": 259.0,
    "Mesa elevable": 429.0,
    "Altavoz inteligente": 69.0,
    "Router WiFi 6": 129.0,
    "Impresora láser": 199.0,
    "Hub USB": 25.0,
}

STATUSES = {"completed": 0.80, "pending": 0.08, "cancelled": 0.07, "refunded": 0.05}

# Nov/Dec peak, summer dip
MONTH_WEIGHTS = [1.0, 0.9, 1.0, 1.0, 1.0, 0.9, 0.8, 0.7, 1.0, 1.1, 1.6, 1.8]

FIRST_NAMES = [
    "Ana",
    "Luis",
    "María",
    "Carlos",
    "Lucía",
    "Javier",
    "Sofía",
    "Miguel",
    "Elena",
    "Pablo",
    "Laura",
    "Diego",
    "Carmen",
    "Andrés",
    "Paula",
    "Jorge",
    "Valeria",
    "Raúl",
    "Isabel",
    "Tomás",
]
LAST_NAMES = [
    "García",
    "Martínez",
    "López",
    "Sánchez",
    "Pérez",
    "Gómez",
    "Fernández",
    "Díaz",
    "Ruiz",
    "Torres",
    "Ramírez",
    "Flores",
    "Romero",
    "Navarro",
    "Castro",
    "Vargas",
    "Morales",
    "Ortiz",
]

ALT_DATE_FORMATS = ["%d/%m/%Y", "%d-%m-%Y", "%b %d %Y"]
INVALID_DATES = ["2025-13-45", "31/02/2025", "", "N/A", "2025/00/10"]

COLUMNS = ["order_id", "order_date", "customer", "country", "product", "amount", "status"]


@dataclass
class Customer:
    name: str
    country: str
    weight: float


def make_customers(rng: random.Random, n: int) -> list[Customer]:
    names: set[str] = set()
    while len(names) < n:
        names.add(f"{rng.choice(FIRST_NAMES)} {rng.choice(LAST_NAMES)} {rng.choice(LAST_NAMES)}")
    countries = list(COUNTRIES)
    c_weights = [COUNTRIES[c][0] for c in countries]
    return [
        Customer(name, rng.choices(countries, c_weights)[0], rng.lognormvariate(0, 0.9))
        for name in sorted(names)
    ]


def random_date(rng: random.Random, year: int) -> date:
    month = rng.choices(range(1, 13), MONTH_WEIGHTS)[0]
    start = date(year, month, 1)
    end = date(year + (month == 12), month % 12 + 1, 1)
    return start + timedelta(days=rng.randrange((end - start).days))


def make_orders(rng: random.Random, n_rows: int, year: int) -> list[dict[str, str]]:
    customers = make_customers(rng, 150)
    cust_weights = [c.weight for c in customers]
    products = list(PRODUCTS)
    statuses = list(STATUSES)
    rows = []
    for i in range(1, n_rows + 1):
        cust = rng.choices(customers, cust_weights)[0]
        product = rng.choice(products)
        qty = rng.choices([1, 2, 3, 4, 5], [0.6, 0.2, 0.1, 0.06, 0.04])[0]
        discount = rng.choice([1.0, 1.0, 1.0, 0.95, 0.9, 0.85])
        rows.append(
            {
                "order_id": f"ORD-{i:06d}",
                "order_date": random_date(rng, year).isoformat(),
                "customer": cust.name,
                "country": cust.country,
                "product": product,
                "amount": f"{PRODUCTS[product] * qty * discount:.2f}",
                "status": rng.choices(statuses, list(STATUSES.values()))[0],
            }
        )
    return rows


def inject_errors(
    rng: random.Random, rows: list[dict[str, str]]
) -> tuple[list[dict[str, str]], dict[str, int]]:
    """Inject errors on disjoint row sets so expected cleaning results are exact."""
    n = len(rows)
    idx = list(range(n))
    rng.shuffle(idx)

    def take(rate: float) -> list[int]:
        k = round(n * rate)
        picked, idx[:] = idx[:k], idx[k:]
        return picked

    # rows that will be rejected by cleaning
    invalid_date = take(0.01)
    missing_amount = take(0.03)
    # recoverable noise (must be fixed, not rejected)
    alt_date = take(0.15)
    country_variant = take(0.05)
    # sources for duplicates: picked from remaining (otherwise valid) rows
    exact_dup_src = take(0.03)
    id_conflict_src = take(0.01)

    for i in invalid_date:
        rows[i]["order_date"] = rng.choice(INVALID_DATES)
    for i in missing_amount:
        rows[i]["amount"] = rng.choice(["", " "])
    for i in alt_date:
        d = date.fromisoformat(rows[i]["order_date"])
        rows[i]["order_date"] = d.strftime(rng.choice(ALT_DATE_FORMATS))
    for i in country_variant:
        rows[i]["country"] = rng.choice(COUNTRIES[rows[i]["country"]][1])

    extra = [dict(rows[i]) for i in exact_dup_src]
    for i in id_conflict_src:
        conflict = dict(rows[i])
        conflict["amount"] = f"{float(conflict['amount']) * rng.uniform(0.5, 1.5):.2f}"
        conflict["status"] = rng.choice(list(STATUSES))
        extra.append(conflict)

    # duplicates are appended after the originals ("re-sent" records), so
    # "keep first occurrence" keeps the original row
    all_rows = rows + extra
    manifest = {
        "base_rows": n,
        "total_rows": len(all_rows),
        "exact_duplicates": len(exact_dup_src),
        "duplicate_order_id": len(id_conflict_src),
        "invalid_date": len(invalid_date),
        "missing_amount": len(missing_amount),
        "alt_date_format": len(alt_date),
        "country_variant": len(country_variant),
        "expected_clean_rows": n - len(invalid_date) - len(missing_amount),
    }
    return all_rows, manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=1200)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--year", type=int, default=2025)
    parser.add_argument("--out", type=Path, default=DATA_DIR / "raw_orders.csv")
    args = parser.parse_args()

    rng = random.Random(args.seed)
    rows, manifest = inject_errors(rng, make_orders(rng, args.rows, args.year))

    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    manifest_path = args.out.with_name("injection_manifest.json")
    manifest_path.write_text(json.dumps(manifest, indent=2))

    print(f"Wrote {len(rows)} rows to {args.out}")
    print(json.dumps(manifest, indent=2))


if __name__ == "__main__":
    main()
