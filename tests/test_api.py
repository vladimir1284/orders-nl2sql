"""Endpoint tests with the LLM mocked.

Unit tests use a fake executor (no database needed). The integration tests at the
bottom run against a real PostgreSQL loaded by `orders.etl.load` and are skipped
when none is reachable (CI always provides one).
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import psycopg
import pytest
from fastapi.testclient import TestClient

from orders.api.executor import PostgresExecutor, QueryExecutionError, QueryResult, _normalize
from orders.api.llm import (
    DataContext,
    LLMAnswer,
    LLMOutputError,
    LLMUnavailableError,
    build_messages,
    parse_answer,
)
from orders.api.main import app, get_executor, get_generator
from orders.config import get_settings

SPAIN_MARCH = (
    "SELECT sum(revenue) AS revenue FROM v_sales_by_month_country "
    "WHERE country_code = 'ES' AND month = DATE '2025-03-01'"
)


class FakeGenerator:
    """Returns scripted answers (or raises scripted exceptions) in order."""

    def __init__(self, *outputs):
        self.outputs = list(outputs)
        self.calls: list[dict] = []

    def generate(self, question, context, feedback=None):
        self.calls.append({"question": question, "context": context, "feedback": feedback})
        out = self.outputs.pop(0)
        if isinstance(out, Exception):
            raise out
        return out


class FakeExecutor:
    def __init__(self):
        self.executed: list[str] = []

    def date_range(self):
        return date(2025, 1, 1), date(2025, 12, 31)

    def run(self, sql):
        self.executed.append(sql)
        return QueryResult(columns=["revenue"], rows=[{"revenue": Decimal("7447.25")}])


@pytest.fixture
def executor():
    return FakeExecutor()


def make_client(generator, executor) -> TestClient:
    app.dependency_overrides[get_generator] = lambda: generator
    app.dependency_overrides[get_executor] = lambda: executor
    return TestClient(app)


@pytest.fixture(autouse=True)
def _clear_overrides():
    yield
    app.dependency_overrides.clear()
    get_settings.cache_clear()


def ask(client, question="¿Cuánto vendimos en España en marzo?"):
    return client.post("/ask", json={"question": question})


def test_ask_happy_path(executor):
    gen = FakeGenerator(LLMAnswer(sql=SPAIN_MARCH, assumptions="Marzo de 2025"))
    resp = ask(make_client(gen, executor))

    assert resp.status_code == 200
    body = resp.json()
    assert body["rows"] == [{"revenue": "7447.25"}]  # Decimal kept exact, as string
    assert body["assumptions"] == "Marzo de 2025"
    assert body["attempts"] == 1
    # validator output is what gets executed; cap + 1 so truncation can be detected
    assert body["sql"].endswith("LIMIT 501")
    assert body["truncated"] is False
    assert executor.executed == [body["sql"]]
    assert gen.calls[0]["context"].max_date == date(2025, 12, 31)


def test_ask_retries_with_feedback_and_recovers(executor):
    gen = FakeGenerator(
        LLMAnswer(sql="SELECT sum(amount::numeric) FROM raw_orders"),
        LLMAnswer(sql=SPAIN_MARCH),
    )
    resp = ask(make_client(gen, executor))

    assert resp.status_code == 200
    assert resp.json()["attempts"] == 2
    assert gen.calls[0]["feedback"] is None
    assert "Table not allowed: raw_orders" in gen.calls[1]["feedback"]


def test_ask_rejects_malicious_sql_and_never_executes_it(executor):
    gen = FakeGenerator(
        LLMAnswer(sql="DROP TABLE orders"),
        LLMAnswer(sql="SELECT 1; DELETE FROM orders"),
    )
    resp = ask(make_client(gen, executor), "borra la tabla de pedidos")

    assert resp.status_code == 422
    detail = resp.json()["detail"]
    assert detail["error"] == "invalid_llm_output"
    assert "Exactly one statement" in detail["message"]
    assert executor.executed == []


def test_ask_llm_unavailable_returns_502(executor):
    gen = FakeGenerator(LLMUnavailableError("APITimeoutError"))
    resp = ask(make_client(gen, executor))

    assert resp.status_code == 502
    assert resp.json()["detail"]["error"] == "llm_unavailable"
    assert executor.executed == []


def test_ask_invalid_llm_json_twice_returns_422(executor):
    bad = LLMOutputError('The LLM response is not a JSON object with keys "sql" and "assumptions".')
    gen = FakeGenerator(bad, bad)
    resp = ask(make_client(gen, executor))

    assert resp.status_code == 422
    assert resp.json()["detail"]["error"] == "invalid_llm_output"


def test_ask_question_not_answerable(executor):
    gen = FakeGenerator(LLMAnswer(sql=None, assumptions="No hay datos de inventario."))
    resp = ask(make_client(gen, executor), "¿cuánto stock queda?")

    assert resp.status_code == 422
    assert resp.json()["detail"] == {
        "error": "question_not_answerable",
        "message": "No hay datos de inventario.",
    }


def test_ask_without_api_key_returns_503(executor, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "")
    get_settings.cache_clear()
    app.dependency_overrides[get_executor] = lambda: executor
    resp = ask(TestClient(app))

    assert resp.status_code == 503
    assert resp.json()["detail"]["error"] == "llm_not_configured"


def test_ask_validates_request_body(executor):
    resp = make_client(FakeGenerator(), executor).post("/ask", json={"question": ""})
    assert resp.status_code == 422


@pytest.mark.parametrize("content", [None, "", "not json", '{"query": "SELECT 1"}', "[]"])
def test_parse_answer_rejects_malformed_output(content):
    with pytest.raises(LLMOutputError):
        parse_answer(content)


def test_prompt_includes_data_range_and_feedback():
    ctx = DataContext(
        min_date=date(2025, 1, 1), max_date=date(2025, 12, 31), today=date(2026, 11, 30)
    )
    messages = build_messages("¿ventas en marzo?", ctx, feedback="Table not allowed: raw_orders.")
    assert "2025-01-01 to 2025-12-31" in messages[0]["content"]
    assert "Today is 2026-11-30" in messages[0]["content"]
    assert "Table not allowed: raw_orders." in messages[-1]["content"]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (Decimal("135"), 135),  # SUM(bigint) comes back as NUMERIC
        (Decimal("0"), 0),
        (Decimal("7447.25"), Decimal("7447.25")),  # money stays exact
        (Decimal("7447.00"), Decimal("7447.00")),
        ("ES", "ES"),
    ],
)
def test_normalize_integer_numerics(value, expected):
    result = _normalize(value)
    assert result == expected and type(result) is type(expected)


# --- integration with a real PostgreSQL --------------------------------------------------


@pytest.fixture(scope="module")
def pg_executor():
    settings = get_settings()
    try:
        with psycopg.connect(settings.reader_database_url, connect_timeout=2) as conn:
            conn.execute("SELECT 1 FROM orders LIMIT 1")
    except psycopg.Error as e:
        pytest.skip(f"No loaded PostgreSQL available: {type(e).__name__}")
    get_settings.cache_clear()
    return PostgresExecutor(settings.reader_database_url)


def test_ask_end_to_end_with_real_database(pg_executor):
    gen = FakeGenerator(LLMAnswer(sql=SPAIN_MARCH, assumptions="Marzo de 2025"))
    resp = ask(make_client(gen, pg_executor))

    assert resp.status_code == 200
    with psycopg.connect(get_settings().database_url) as conn:
        expected = conn.execute(
            "SELECT sum(amount) FROM orders WHERE country_code = 'ES' AND status = 'completed'"
            " AND order_date >= '2025-03-01' AND order_date < '2025-04-01'"
        ).fetchone()[0]
    assert Decimal(str(resp.json()["rows"][0]["revenue"])) == expected


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT count(*) FROM raw_orders",
        "SELECT count(*) FROM rejected_orders",
        "CREATE TABLE stolen AS SELECT * FROM orders",
        "SELECT pg_read_file('/etc/passwd')",
        "SELECT pg_ls_dir('.')",
        "SELECT lo_import('/etc/passwd')",
        "SELECT lo_export(1, '/tmp/out')",
        "SELECT query_to_xml('select * from raw_orders', true, true, '')",
        "SELECT current_setting('data_directory')",
    ],
)
def test_reader_role_blocks_even_if_validator_is_bypassed(pg_executor, sql):
    """Second layer: the DB role itself refuses, independently of the validator."""
    with pytest.raises(QueryExecutionError):
        pg_executor.run(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT pg_sleep(3)",
        # Changing the timeout inside the query does not disarm the running statement's timer.
        "SELECT set_config('statement_timeout', '0', false), pg_sleep(3)",
    ],
)
def test_statement_timeout_cancels_slow_queries(pg_executor, sql):
    fast = PostgresExecutor(get_settings().reader_database_url, timeout="500ms")
    with pytest.raises(QueryExecutionError, match="statement timeout"):
        fast.run(sql)


def test_ask_reports_truncation_with_real_database(pg_executor):
    gen = FakeGenerator(LLMAnswer(sql="SELECT order_id FROM orders ORDER BY order_id"))
    body = ask(make_client(gen, pg_executor), "dame todos los pedidos").json()

    assert body["row_count"] == get_settings().max_rows
    assert body["truncated"] is True


def test_ask_sum_of_counts_is_integer_with_real_database(pg_executor):
    gen = FakeGenerator(LLMAnswer(sql="SELECT sum(orders) AS n FROM v_sales_by_month_country"))
    body = ask(make_client(gen, pg_executor)).json()

    assert isinstance(body["rows"][0]["n"], int)
    assert body["truncated"] is False
