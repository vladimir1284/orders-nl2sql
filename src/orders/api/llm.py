"""LLM client that turns a natural-language question into a SQL query.

The `SQLGenerator` protocol is what the API depends on; tests inject a fake.
`OpenAICompatibleGenerator` works with DeepSeek (default) and with any
OpenAI-compatible endpoint (OpenAI, Azure OpenAI, local vLLM...).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from typing import Protocol

import openai
from pydantic import BaseModel, ValidationError

SCHEMA_DESCRIPTION = """\
Tables and views you may query (PostgreSQL). No other table exists for you.

orders                       -- one row per clean order
  order_id      text         -- e.g. 'ORD-000123'
  order_date    date
  customer      text         -- customer full name
  country_code  char(2)      -- ISO code: ES, MX, AR, CO, CL, FR, PT
  country_name  text         -- Spanish name: 'España', 'México', 'Argentina', 'Colombia',
                             --   'Chile', 'Francia', 'Portugal'
  product       text
  amount        numeric(12,2) -- EUR
  status        text         -- 'completed' | 'pending' | 'cancelled' | 'refunded'

v_sales_by_month_country     -- completed sales aggregated
  month         date         -- first day of the month, e.g. DATE '2025-03-01'
  country_code  char(2)
  country_name  text
  orders        bigint
  revenue       numeric      -- EUR

v_top_customers              -- top 10 customers by completed sales
  customer      text
  orders        bigint
  revenue       numeric      -- EUR
"""

SYSTEM_PROMPT = """\
You translate business questions (usually in Spanish) into ONE read-only PostgreSQL SELECT query.

{schema}
Business rules:
- "Sales"/"ventas"/"vendimos"/"facturación" means revenue of orders with status = 'completed' only.
- All amounts are in EUR.
- Filter countries by country_code (e.g. España -> 'ES').
- Prefer the views when they answer the question directly.
- Data covers {min_date} to {max_date}. Today is {today}.
  If the question gives a month without a year, use the most recent such month within the data
  and say so in "assumptions".

Respond ONLY with a JSON object with exactly these keys:
{{"sql": "<a single SELECT statement, no trailing semicolon>",
  "assumptions": "<short explanation in the user's language of any interpretation you made>"}}
If the question cannot be answered with these tables, respond with
{{"sql": null, "assumptions": "<why it cannot be answered>"}}.
Never write INSERT/UPDATE/DELETE/DDL, never use other tables or system catalogs.
"""


class LLMUnavailableError(Exception):
    """The LLM provider could not be reached or failed (network, auth, timeout, 5xx)."""


class LLMOutputError(Exception):
    """The LLM answered, but not with the expected JSON structure."""


class LLMAnswer(BaseModel):
    sql: str | None
    assumptions: str = ""


@dataclass(frozen=True)
class DataContext:
    min_date: date
    max_date: date
    today: date


class SQLGenerator(Protocol):
    def generate(
        self, question: str, context: DataContext, feedback: str | None = None
    ) -> LLMAnswer: ...


def build_messages(question: str, context: DataContext, feedback: str | None) -> list[dict]:
    system = SYSTEM_PROMPT.format(
        schema=SCHEMA_DESCRIPTION,
        min_date=context.min_date.isoformat(),
        max_date=context.max_date.isoformat(),
        today=context.today.isoformat(),
    )
    messages = [{"role": "system", "content": system}, {"role": "user", "content": question}]
    if feedback:
        messages.append(
            {
                "role": "user",
                "content": f"Your previous answer was rejected: {feedback}\n"
                "Return a corrected JSON object following the rules.",
            }
        )
    return messages


def parse_answer(content: str | None) -> LLMAnswer:
    if not content:
        raise LLMOutputError("The LLM returned an empty response.")
    try:
        return LLMAnswer.model_validate(json.loads(content))
    except (json.JSONDecodeError, ValidationError) as e:
        raise LLMOutputError(
            'The LLM response is not a JSON object with keys "sql" and "assumptions".'
        ) from e


class OpenAICompatibleGenerator:
    def __init__(self, api_key: str, base_url: str, model: str, timeout: float = 30.0):
        self._client = openai.OpenAI(
            api_key=api_key, base_url=base_url, timeout=timeout, max_retries=1
        )
        self._model = model

    def generate(
        self, question: str, context: DataContext, feedback: str | None = None
    ) -> LLMAnswer:
        try:
            response = self._client.chat.completions.create(
                model=self._model,
                messages=build_messages(question, context, feedback),
                response_format={"type": "json_object"},
                temperature=0,
                max_tokens=800,
            )
        except openai.OpenAIError as e:
            raise LLMUnavailableError(f"LLM provider error: {type(e).__name__}") from e
        return parse_answer(response.choices[0].message.content)
