---
type: adr
status: accepted
date: 2026-12-14
---

# ADR-112: Demo profiles and hosted data boundaries

## Decision

The local launcher selects one profile. Desktop clients can connect to a dedicated Supabase PostgreSQL database over verified TLS. The development profile uses local Supabase. Both keep the portal and simulator on loopback.

The Space connects to a dedicated [Supabase session pooler](https://supabase.com/docs/guides/database/connecting-to-postgres) with verified TLS. A ledger reader creates temporary views and changes its role before querying. Those views and permissions must stay on the same PostgreSQL session across transaction boundaries.

The [runtime login](../../scripts/space_access.sql) reads recordings, creates account projections and stores session data. The simulator checks ownership before reading or changing a branch. The SQL tool runs under a separate role that can read only the payment views granted by the application. Database migrations and seed imports run separately with elevated access.

The Space runs one API process with one shared store. Its [simulator pool](ADR-026-the-store-serialises-the-writes-of-a-branch.md) uses up to four of the login's twelve database connections. Ledger queries, recording reads and other operations share the remaining capacity.

Public investigations and case reviews disable automatic tracing. Both share a sender that reports operational counts to one LangSmith project. A review sends its duration, event count, success flag and whether a human decision is pending. The server logs the random trace ID after acceptance. It drops overlapping reports so tracing outages cannot delay answers. The [demo guide](../demo.md) describes setup and verification.

## Consequences

The host must reach the pooler on port 5432. Startup stops if the database or its expected generation is unavailable. A Space restart leaves the hosted records in place. Simulator branches remain subject to session ownership and expiry.
