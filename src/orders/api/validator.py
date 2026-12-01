"""Static validation of LLM-generated SQL before execution (first security layer).

This layer gives fast, explainable rejections (which are also fed back to the LLM
on retry). It is NOT the only barrier: the query then runs as the least-privilege
`nl_reader` role inside a READ ONLY transaction with a statement timeout.
"""

from __future__ import annotations

import logging

import sqlglot
from sqlglot import exp

ALLOWED_TABLES = frozenset({"orders", "v_sales_by_month_country", "v_top_customers"})
ALLOWED_SCHEMAS = frozenset({"", "public"})

# Nodes that write, change state, or escape the query sandbox, anywhere in the tree
# (e.g. Postgres allows `WITH x AS (DELETE ... RETURNING *) SELECT ...`).
FORBIDDEN_NODES: tuple[type[exp.Expression], ...] = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Merge,
    exp.Create,
    exp.Drop,
    exp.Alter,
    exp.TruncateTable,
    exp.Copy,
    exp.Command,
    exp.Set,
    exp.Transaction,
    exp.Commit,
    exp.Rollback,
)

# Functions that read files, sleep, execute dynamic SQL or touch server config.
FORBIDDEN_FUNCTION_PREFIXES = ("pg_", "lo_", "dblink", "set_config", "current_setting")
FORBIDDEN_FUNCTIONS = frozenset(
    {
        "query_to_xml",
        "query_to_xml_and_xmlschema",
        "query_to_xmlschema",
        "cursor_to_xml",
        "table_to_xml",
        "table_to_xml_and_xmlschema",
        "database_to_xml",
        "schema_to_xml",
        "version",
        "current_version",  # sqlglot parses version() into exp.CurrentVersion
        "inet_server_addr",
    }
)

logging.getLogger("sqlglot").setLevel(logging.ERROR)


class SQLValidationError(ValueError):
    """The SQL is not acceptable; the message is safe to show to users and to the LLM."""


def _function_name(func: exp.Func) -> str:
    if isinstance(func, exp.Anonymous):
        # .name strips identifier quoting, so "pg_sleep"(1) is caught like pg_sleep(1).
        return func.name.lower()
    return func.sql_name().lower()


def validate_sql(sql: str, max_rows: int = 500) -> str:
    """Validate a single read-only SELECT over the allowed tables.

    Returns the normalized SQL (Postgres dialect) with a LIMIT of at most `max_rows`.
    Raises SQLValidationError with a human-readable reason otherwise.
    """
    if not sql or not sql.strip():
        raise SQLValidationError("Empty SQL.")

    try:
        statements = [s for s in sqlglot.parse(sql, read="postgres") if s is not None]
    except sqlglot.errors.ParseError as e:
        raise SQLValidationError(f"SQL could not be parsed: {str(e).splitlines()[0]}") from e

    if len(statements) != 1:
        raise SQLValidationError(f"Exactly one statement is allowed, got {len(statements)}.")
    tree = statements[0]

    if not isinstance(tree, exp.Select | exp.SetOperation):
        raise SQLValidationError(f"Only SELECT queries are allowed, got {tree.key.upper()}.")

    for node in tree.walk():
        if isinstance(node, FORBIDDEN_NODES):
            raise SQLValidationError(f"Forbidden operation: {node.key.upper()}.")
        if isinstance(node, exp.Select):
            if node.args.get("into"):
                raise SQLValidationError("SELECT ... INTO is not allowed.")
            if node.args.get("locks"):
                raise SQLValidationError("Row locking clauses (FOR UPDATE/SHARE) are not allowed.")
        if isinstance(node, exp.Func):
            name = _function_name(node)
            if name in FORBIDDEN_FUNCTIONS or name.startswith(FORBIDDEN_FUNCTION_PREFIXES):
                raise SQLValidationError(f"Function not allowed: {name}.")

    cte_names = {cte.alias_or_name.lower() for cte in tree.find_all(exp.CTE)}
    for table in tree.find_all(exp.Table):
        if not isinstance(table.this, exp.Identifier):
            raise SQLValidationError("Table functions are not allowed in FROM.")
        name = table.name.lower()
        schema = (table.db or "").lower()
        if schema not in ALLOWED_SCHEMAS or table.catalog:
            raise SQLValidationError(f"Schema not allowed: {table.sql('postgres')}.")
        if name in cte_names and not schema:
            continue
        if name not in ALLOWED_TABLES:
            allowed = ", ".join(sorted(ALLOWED_TABLES))
            raise SQLValidationError(f"Table not allowed: {name}. Allowed tables: {allowed}.")

    tree = _enforce_limit(tree, max_rows)
    return tree.sql(dialect="postgres")


def _enforce_limit(tree: exp.Expression, max_rows: int) -> exp.Expression:
    limit = tree.args.get("limit")
    if limit is not None:
        value = limit.expression
        if isinstance(value, exp.Literal) and value.is_int and int(value.name) <= max_rows:
            return tree
    return tree.limit(max_rows)
