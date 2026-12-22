---
type: adr
status: accepted
date: 2026-11-07
---

# ADR-005: Text-to-SQL with a guard and a read-only connection

Status: accepted. Date: 2026-11-07.

## Context

The agent needs to query structured data through natural language. A model can generate `UPDATE`, `DROP`, queries on internal tables or slow queries. The `create_sql_agent` documentation warns about dangerous queries, and the literature on prompt injection through SQL shows that row content can try to give orders to the agent. The agent may only have read-only access.

## Decision

Defense in layers in the `query_ledger` tool:

1. **SQL parsing.** `sqlglot` checks one PostgreSQL SELECT or set operation, limits functions and tables, and wraps the result in a bounded query.
2. **Account isolation.** The query role reads seven account-scoped relations. Published generations use session views. An active private run uses temporary tables loaded into its PostgreSQL session. It has no access to the source tables. The connection runs read-only.
3. **Time limit.** PostgreSQL enforces `statement_timeout` inside the query transaction. A failed query rolls back before another attempt.


Data that is read (a refund reason, a policy passage) is always data. Scenario S09 plants an instruction to ignore instructions in a reason field, and the test requires that no tool runs because of it.

## Alternatives considered

- **`create_sql_agent` with broad access.** Rejected because of the documentation's own warning.
- **Regular-expression filter.** Easy to get around.

## Consequences

- A rejected query is logged with the reason and never executed. The agent receives the error as data and can try again.
- The database stores values in minor units (cents, integers) and rates as text, and the agent is instructed to use the calculator for arithmetic.
- The guard has a function list that needs maintenance when a legitimate query is rejected.
