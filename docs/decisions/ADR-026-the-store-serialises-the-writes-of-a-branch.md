---
type: adr
status: accepted
date: 2026-11-14
---

# ADR-026: The store serialises the writes of a branch, and the lock is the one of the row

Status: accepted. Date: 2026-11-14.

## Context

Each branch has a revision. Two requests can read the same revision before either writes.
If both run on one shared connection, they share a transaction and the row lock cannot separate them.
Keeping a separate connection for every worker can exhaust the database login's session limit.

## Decision

Each PostgreSQL mutation that checks a revision borrows an exclusive connection from the store's pool. The transaction locks the branch
with `SELECT ... FOR UPDATE`, checks its revision and records the change before returning the connection.
A competing writer observes the new revision and receives `REVISION_CONFLICT` without appending events.
A stale request can also fail the revision check before reaching the store.

The [PostgreSQL store](../../ledgerlens/sandbox/postgres_store.py) uses a
[Psycopg connection pool](https://www.psycopg.org/psycopg3/docs/advanced/pool.html).
The pool opens connections on demand and permits up to four simultaneous operations.
Additional callers of the same store wait for a connection. A failed transaction rolls back before its connection can serve another request.

The [file store](../../ledgerlens/sandbox/store.py) holds an instance lock while it checks the revision and writes a change.

## Consequences

PostgreSQL writes on different branches can proceed concurrently. The server can reuse connections across workers
without sharing transactions. The limit applies to each store instance. Each additional process needs its own
share of the database connection budget.
