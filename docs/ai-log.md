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
