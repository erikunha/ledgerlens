---
type: adr
status: accepted
date: 2026-11-14
---

# ADR-020: Store simulator branches in PostgreSQL

## Decision

The API, the sandbox maintenance commands and Docker Compose use the ledger database for simulator branches, events and command receipts. `LEDGERLENS_SANDBOX_DATABASE_URL` selects a dedicated PostgreSQL database. Configure one of the two connections before starting the simulator.

## Persistence and access

Visitor operations check the owner session. The cleanup worker finds expired branches across sessions and deletes each one using its recorded owner. A unique key on the branch and event identifier prevents duplicate events. A unique key on the branch and command key preserves the original receipt on retry. The expiry index supports cleanup. The server owns the tables and their sequences. The Supabase Data API roles have no direct access.

The [Supabase migration](../../supabase/migrations/20261213000800_ledgerlens_sandbox.sql) installs the tables with the application. The [schema command](../../scripts/apply_sandbox_schema.py) installs or upgrades a dedicated database. Reapplying the schema preserves existing branches. The [file import](../../scripts/import_sandbox_branches.py) copies branch history from a stopped file store and rejects a conflicting destination.

## Verification

The store contract exercises the PostgreSQL implementation in an isolated test schema and the file adapter in a temporary folder. The import command reads the files in each previous branch directory. The default Compose profile starts the API and portal. The `legacy-sandbox` profile can open an existing standalone database volume.
