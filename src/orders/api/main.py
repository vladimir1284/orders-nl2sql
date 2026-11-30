"""FastAPI app: natural-language questions -> validated read-only SQL -> results.

Run: uv run uvicorn orders.api.main:app --reload
"""

from __future__ import annotations

import logging
from datetime import date
from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field

from orders.api.executor import PostgresExecutor, QueryExecutionError, QueryExecutor
from orders.api.llm import (
    DataContext,
    LLMOutputError,
    LLMUnavailableError,
    OpenAICompatibleGenerator,
    SQLGenerator,
)
from orders.api.validator import SQLValidationError, validate_sql
from orders.config import get_settings

logger = logging.getLogger("orders.api")

MAX_ATTEMPTS = 2  # first try + one retry with the rejection reason as feedback

app = FastAPI(
    title="Orders NL→SQL",
    description="Ask questions about orders in natural language.",
    version="0.1.0",
)


class AskRequest(BaseModel):
    question: str = Field(
        min_length=3, max_length=500, examples=["¿Cuánto vendimos en España en marzo?"]
    )


class AskResponse(BaseModel):
    question: str
    sql: str
    assumptions: str
    columns: list[str]
    rows: list[dict[str, Any]]
    row_count: int
    truncated: bool = Field(description="True if the result had more rows than the row cap.")
    attempts: int


def get_generator() -> SQLGenerator:
    settings = get_settings()
    if not settings.deepseek_api_key:
        raise HTTPException(
            status_code=503,
            detail={"error": "llm_not_configured", "message": "DEEPSEEK_API_KEY is not set."},
        )
    return OpenAICompatibleGenerator(
        api_key=settings.deepseek_api_key,
        base_url=settings.llm_base_url,
        model=settings.llm_model,
        timeout=settings.llm_timeout_seconds,
    )


def get_executor() -> QueryExecutor:
    settings = get_settings()
    return PostgresExecutor(settings.reader_database_url, max_rows=settings.max_rows)


def _error(status: int, code: str, message: str, **extra: Any) -> HTTPException:
    return HTTPException(status_code=status, detail={"error": code, "message": message, **extra})


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/ask", response_model=AskResponse)
def ask(
    body: AskRequest,
    generator: Annotated[SQLGenerator, Depends(get_generator)],
    executor: Annotated[QueryExecutor, Depends(get_executor)],
) -> AskResponse:
    try:
        min_date, max_date = executor.date_range()
    except QueryExecutionError as e:
        raise _error(503, "database_unavailable", str(e)) from e
    except Exception as e:  # connection refused, bad URL...
        logger.exception("database unavailable")
        raise _error(503, "database_unavailable", "Could not connect to the database.") from e
    context = DataContext(min_date=min_date, max_date=max_date, today=date.today())

    feedback: str | None = None
    last_sql: str | None = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            answer = generator.generate(body.question, context, feedback)
        except LLMUnavailableError as e:
            logger.warning("LLM unavailable: %s", e)
            raise _error(
                502, "llm_unavailable", "The language model is not available right now."
            ) from e
        except LLMOutputError as e:
            feedback = str(e)
            continue

        if answer.sql is None:
            raise _error(
                422,
                "question_not_answerable",
                answer.assumptions or "The question cannot be answered with the available data.",
            )

        last_sql = answer.sql
        try:
            # one extra row lets the executor detect (and report) truncation
            safe_sql = validate_sql(answer.sql, max_rows=get_settings().max_rows + 1)
        except SQLValidationError as e:
            logger.info("attempt %d rejected: %s | sql=%s", attempt, e, answer.sql)
            feedback = f"{e} SQL was: {answer.sql}"
            continue

        try:
            result = executor.run(safe_sql)
        except QueryExecutionError as e:
            raise _error(400, "query_failed", f"The query failed: {e}", sql=safe_sql) from e

        return AskResponse(
            question=body.question,
            sql=safe_sql,
            assumptions=answer.assumptions,
            columns=result.columns,
            rows=result.rows,
            row_count=len(result.rows),
            truncated=result.truncated,
            attempts=attempt,
        )

    raise _error(
        422,
        "invalid_llm_output",
        f"The language model did not produce a valid query after {MAX_ATTEMPTS} attempts:"
        f" {feedback}",
        sql=last_sql,
    )
