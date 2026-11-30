-- Business rule: only 'completed' orders count as sales
-- (pending is not yet revenue; cancelled and refunded are not revenue).

CREATE VIEW v_sales_by_month_country AS
SELECT
    date_trunc('month', order_date)::date AS month,
    country_code,
    country_name,
    count(*)                              AS orders,
    sum(amount)                           AS revenue
FROM orders
WHERE status = 'completed'
GROUP BY 1, 2, 3;

COMMENT ON VIEW v_sales_by_month_country IS 'Completed sales (EUR) per calendar month and country.';

CREATE VIEW v_top_customers AS
SELECT
    customer,
    count(*)     AS orders,
    sum(amount)  AS revenue
FROM orders
WHERE status = 'completed'
GROUP BY customer
ORDER BY revenue DESC, customer
LIMIT 10;

COMMENT ON VIEW v_top_customers IS 'Top 10 customers by completed sales (EUR).';
