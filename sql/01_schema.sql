-- Full rebuild from the CSV: the pipeline is idempotent (drop + recreate + load).
DROP VIEW IF EXISTS v_top_customers;
DROP VIEW IF EXISTS v_sales_by_month_country;
DROP TABLE IF EXISTS rejected_orders;
DROP TABLE IF EXISTS orders;
DROP TABLE IF EXISTS raw_orders;

-- Raw layer: the CSV as-is, everything TEXT, for traceability. NOT exposed to the LLM.
CREATE TABLE raw_orders (
    source_row  INT PRIMARY KEY,           -- line number in the CSV (header = 1)
    order_id    TEXT,
    order_date  TEXT,
    customer    TEXT,
    country     TEXT,
    product     TEXT,
    amount      TEXT,
    status      TEXT,
    loaded_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Clean layer: typed, constrained. Exposed to the LLM.
CREATE TABLE orders (
    order_id      TEXT PRIMARY KEY,
    order_date    DATE NOT NULL,
    customer      TEXT NOT NULL,
    country_code  CHAR(2) NOT NULL,         -- ISO 3166-1 alpha-2, e.g. 'ES'
    country_name  TEXT NOT NULL,            -- Spanish display name, e.g. 'España'
    product       TEXT NOT NULL,
    amount        NUMERIC(12, 2) NOT NULL CHECK (amount >= 0),  -- EUR
    status        TEXT NOT NULL CHECK (status IN ('completed', 'pending', 'cancelled', 'refunded')),
    source_row    INT NOT NULL REFERENCES raw_orders (source_row)
);
CREATE INDEX orders_order_date_idx ON orders (order_date);
CREATE INDEX orders_country_code_idx ON orders (country_code);

-- Quarantine: rows that could not be cleaned, with the reason. NOT exposed to the LLM.
CREATE TABLE rejected_orders (
    source_row  INT PRIMARY KEY REFERENCES raw_orders (source_row),
    reason      TEXT NOT NULL
);

COMMENT ON TABLE orders IS 'Clean orders. Sales = status completed. Amounts in EUR.';
