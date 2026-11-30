# AI usage log

Running log of how AI (Claude Code, model Claude Opus) was used while building this project:
what was asked, what was accepted as-is, and what was corrected by me.

## 1. Design discussion
- **Asked:** propose an architecture for the test given the target role (Python + data, LLMs, Azure, Postgres).
- **Accepted:** raw → clean → views layering; `rejected_orders` quarantine instead of silently dropping rows;
  defense in depth for the SQL (sqlglot allowlist + read-only Postgres role + read-only transaction + timeout).
- **Changed by me:** AI proposed DuckDB for zero-infra; I chose PostgreSQL because it is what the role uses.
  AI proposed Claude as LLM; I use DeepSeek (my available account) through its OpenAI-compatible API.
- **Decided together:** flat `orders` table instead of a star schema (fewer joins = more reliable LLM SQL),
  "sales" = only `completed` orders, single currency (EUR).

## 2. Scaffold
- AI's first `uv sync` failed: uv picked Python 3.14 and `pgserver` has no wheel for it. Pinned Python 3.12.

## 3. Data generator
- **Asked:** a seeded generator with realistic distributions and deliberate errors.
- **Accepted:** errors injected on *disjoint* rows plus a `injection_manifest.json` with exact counts,
  so the cleaning step can be verified against ground truth instead of "looks about right".
- **Reviewed:** slash dates are always generated as dd/mm, so the cleaning rule "slash = dd/mm"
  is correct by construction; this is documented as an assumption about the source system.

## 4. Cleaning
- **Accepted:** pure functions (`parse_date`, `parse_amount`, `normalize_country`) + `clean()` that returns
  clean rows, rejected rows with a reason, and a report. Invariant tested:
  `clean + rejected + exact_duplicates == input`.
- **Decisions reviewed:** empty amounts are rejected, never imputed as 0 (would understate revenue);
  for conflicting `order_id`s the first occurrence wins; negative amounts are rejected.
- **Test that compares against ground truth:** the generator's manifest must match the cleaning report exactly.

## 5. Schema, views, reader role, loader
- **Caught on review of real output:** the AI's Pareto(α=1.3) customer weights put 723 of 1152 orders on a
  single customer, making the top-10 view meaningless. Switched to a lognormal (max customer ≈ 8% of orders).
  Lesson: the manifest test passed, but only looking at the business output revealed the problem.
- **Verified manually** that the `nl_reader` role is blocked by Postgres itself (not just by the validator):
  `raw_orders`/`rejected_orders` → permission denied, `CREATE TABLE` → read-only transaction,
  `pg_read_file` → permission denied, `pg_sleep(6)` → statement timeout.

## 6. SQL validator
- **Approach:** before writing it, I had the AI probe how sqlglot actually parses each edge case
  (data-modifying CTEs, `SELECT INTO`, `FOR UPDATE`, `COPY`, table functions, `query_to_xml`)
  instead of trusting its memory of the AST.
- **Accepted:** single statement; root must be SELECT/UNION; walk the whole tree for DML/DDL nodes
  (Postgres allows `WITH x AS (DELETE ... RETURNING *) SELECT ...`); table allowlist with CTE names excluded;
  function denylist (`pg_*`, `dblink`, `*_to_xml`, `set_config`...); LIMIT forced to ≤ 500.
- **Known limitation, accepted on purpose:** a function denylist is never complete. That is why the
  read-only role is the real boundary (e.g. `query_to_xml('select * from raw_orders')` would also fail
  at the DB with permission denied).
- **Fixed:** one test used `match=""`, which always passes. Pytest warned about it; it now checks the parse error.

## 7. LLM client and /ask endpoint
- **Accepted:** `SQLGenerator` protocol + `OpenAICompatibleGenerator` (DeepSeek via `base_url`; the same
  class works with OpenAI or Azure OpenAI). JSON mode, temperature 0, schema + business rules + real data
  date range + today's date in the system prompt, so "marzo" without a year is resolved and reported in
  `assumptions`.
- **Accepted:** one retry where the validator's rejection reason is sent back to the LLM.
  DB execution errors are *not* retried (kept simple; listed under "more time").
- **Accepted:** explicit error contract: 502 LLM unavailable, 503 LLM not configured / DB down,
  422 invalid LLM output after retry or unanswerable question, 400 query failed.
- **Corrected:** a test expected revenue as a float; Pydantic v2 returns `Decimal` as a string. I kept the
  string (exact money values) and fixed the test instead of converting to float.
- **Tests:** endpoint tests use a fake LLM and a fake executor through `app.dependency_overrides`;
  integration tests run against real Postgres and also prove the DB role blocks hidden tables
  even when the validator is bypassed.
