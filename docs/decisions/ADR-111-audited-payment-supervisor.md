---
type: adr
status: accepted
date: 2026-12-12
---

# ADR-111: A supervisor releases independently audited payment evidence

A payment explanation can quote a valid amount and still leave part of a customer's question unanswered. Release requires both source verification and a check against the question.

## Decision

The supervisor delegates investigation and audit to separate tools. The audit request freezes the question, proposal, claims, citation IDs, revision and corpus version. The auditor resolves these IDs in the authenticated account. It cannot use the investigator's vote as evidence.

A source failure blocks automatic release. Each human decision binds to a particular interruption and revision. Editing the proposal opens a new audit. Supabase PostgreSQL stores account-scoped checkpoints, review decisions and A2A tasks. The investigator and auditor read the ledger and policies with their own scoped sessions. Only complete tool exchanges inside the context limit enter a later prompt. Public events identify the transition and its origin.

## Alternatives

A single investigator can produce answers with lower coordination cost. Its own assertion cannot establish independent source verification. A peer network would need another owner for release and review. The supervisor gives those two decisions one owner. An Agents SDK auditor can use the same contract and validators, which makes its output directly comparable.

## Consequences

An audit adds scoped source reads. Missing evidence can keep a case open across processes. Agent Server exposes a native interrupt and checks the reviewer's role on resume. The CLI supports approval, editing and rejection across restarts. Both surfaces use the application's PostgreSQL investigation and decision records.
