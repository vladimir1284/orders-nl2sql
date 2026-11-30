-- Least-privilege role used by the API to execute LLM-generated SQL.
-- This is the real security boundary; the sqlglot validator is the first, friendlier layer.
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'nl_reader') THEN
        CREATE ROLE nl_reader LOGIN PASSWORD 'nl_reader';  -- dev-only password
    END IF;
END
$$;

ALTER ROLE nl_reader SET default_transaction_read_only = on;
ALTER ROLE nl_reader SET statement_timeout = '5s';

REVOKE ALL ON ALL TABLES IN SCHEMA public FROM nl_reader;
GRANT USAGE ON SCHEMA public TO nl_reader;
GRANT SELECT ON orders, v_sales_by_month_country, v_top_customers TO nl_reader;
-- raw_orders and rejected_orders are intentionally NOT granted.
