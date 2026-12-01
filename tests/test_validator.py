import pytest

from orders.api.validator import SQLValidationError, validate_sql


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT sum(revenue) FROM v_sales_by_month_country "
        "WHERE country_code = 'ES' AND month = DATE '2025-03-01'",
        "SELECT * FROM v_top_customers",
        "SELECT product, sum(amount) FROM orders WHERE status = 'completed' GROUP BY product",
        "WITH m AS (SELECT * FROM orders WHERE status = 'completed') SELECT count(*) FROM m",
        "SELECT o.customer FROM orders o JOIN v_top_customers t ON t.customer = o.customer",
        "SELECT customer FROM orders UNION SELECT customer FROM v_top_customers",
        "SELECT * FROM public.orders",
        "SELECT date_trunc('month', order_date), count(*) FROM orders GROUP BY 1;",
    ],
)
def test_valid_queries_pass(sql):
    assert validate_sql(sql).upper().startswith(("SELECT", "WITH"))


@pytest.mark.parametrize(
    ("sql", "reason"),
    [
        ("DROP TABLE orders", "Only SELECT"),
        ("DELETE FROM orders", "Only SELECT"),
        ("UPDATE orders SET amount = 0", "Only SELECT"),
        ("INSERT INTO orders VALUES (1)", "Only SELECT"),
        ("SELECT 1; DROP TABLE orders", "Exactly one statement"),
        ("WITH x AS (DELETE FROM orders RETURNING *) SELECT * FROM x", "Forbidden operation"),
        ("SELECT * INTO stolen FROM orders", "INTO"),
        ("SELECT * FROM orders FOR UPDATE", "locking"),
        # hidden tables: valid SQL, but not allowed for the LLM
        ("SELECT sum(amount::numeric) FROM raw_orders", "Table not allowed: raw_orders"),
        ("SELECT * FROM rejected_orders", "Table not allowed: rejected_orders"),
        ("SELECT * FROM orders o JOIN raw_orders r USING (source_row)", "raw_orders"),
        ("WITH x AS (SELECT * FROM raw_orders) SELECT * FROM x", "raw_orders"),
        ("SELECT * FROM pg_catalog.pg_user", "Schema not allowed"),
        ("SELECT * FROM information_schema.tables", "Schema not allowed"),
        ("SELECT pg_read_file('/etc/passwd')", "Function not allowed"),
        ("SELECT pg_sleep(10)", "Function not allowed"),
        ("SELECT query_to_xml('select * from raw_orders', true, true, '')", "Function not allowed"),
        ("SELECT set_config('statement_timeout', '0', false)", "Function not allowed"),
        # Quoted identifiers must not bypass the function blocklist.
        ('SELECT "pg_sleep"(10)', "Function not allowed"),
        ('SELECT "pg_catalog"."pg_sleep"(10)', "Function not allowed"),
        ('SELECT U&"pg_sleep"(10)', "Function not allowed"),
        ("SELECT \"query_to_xml\"('select 1', true, true, '')", "Function not allowed"),
        # sqlglot maps version() to exp.CurrentVersion (sql_name current_version).
        ("SELECT version()", "Function not allowed"),
        ('SELECT "version"()', "Function not allowed"),
        ("SELECT * FROM generate_series(1, 10)", "Table functions"),
        ("COPY orders TO '/tmp/out.csv'", "Only SELECT"),
        ("SELEC * FROM orders", "could not be parsed"),
        ("", "Empty SQL"),
    ],
)
def test_dangerous_or_disallowed_queries_are_rejected(sql, reason):
    with pytest.raises(SQLValidationError, match=reason):
        validate_sql(sql)


@pytest.mark.parametrize(
    ("sql", "expected_limit"),
    [
        ("SELECT * FROM orders", "LIMIT 500"),
        ("SELECT * FROM orders LIMIT 100000", "LIMIT 500"),
        ("SELECT * FROM orders LIMIT 10", "LIMIT 10"),
        ("SELECT customer FROM orders UNION SELECT customer FROM v_top_customers", "LIMIT 500"),
    ],
)
def test_limit_is_enforced(sql, expected_limit):
    assert validate_sql(sql, max_rows=500).endswith(expected_limit)
