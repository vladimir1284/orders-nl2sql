"""Execute validated SQL as the least-privilege `nl_reader` role (second security layer)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any, Protocol

import psycopg


class QueryExecutionError(Exception):
    """The database rejected or failed the query; message is safe to show."""


@dataclass
class QueryResult:
    columns: list[str]
    rows: list[dict[str, Any]]


class QueryExecutor(Protocol):
    def run(self, sql: str) -> QueryResult: ...

    def date_range(self) -> tuple[date, date]: ...


class PostgresExecutor:
    def __init__(self, reader_url: str, max_rows: int = 500, timeout: str = "5s"):
        self._url = reader_url
        self._max_rows = max_rows
        self._timeout = timeout

    def _connect(self) -> psycopg.Connection:
        conn = psycopg.connect(self._url, connect_timeout=5)
        conn.read_only = True  # BEGIN READ ONLY, on top of the role default
        return conn

    def run(self, sql: str) -> QueryResult:
        try:
            with self._connect() as conn, conn.cursor() as cur:
                cur.execute("SELECT set_config('statement_timeout', %s, true)", (self._timeout,))
                cur.execute(sql)
                columns = [d.name for d in cur.description or []]
                rows = [dict(zip(columns, r, strict=True)) for r in cur.fetchmany(self._max_rows)]
                return QueryResult(columns=columns, rows=rows)
        except psycopg.Error as e:
            primary = e.diag.message_primary if e.diag else None
            raise QueryExecutionError(primary or type(e).__name__) from e

    def date_range(self) -> tuple[date, date]:
        with self._connect() as conn:
            row = conn.execute("SELECT min(order_date), max(order_date) FROM orders").fetchone()
        if not row or row[0] is None:
            raise QueryExecutionError("The orders table is empty; run the loader first.")
        return row[0], row[1]
