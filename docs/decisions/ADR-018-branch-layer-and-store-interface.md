---
type: adr
status: accepted
date: 2026-11-14
---

# ADR-018: The branch layer sits behind a store interface and the base of a branch is a canonical hash

Status: accepted. Date: 2026-11-14.

## Context

The phase R2 gives every visitor a private working copy of a published case. The feature specification
(`specs/002-r2-visitor-sandbox/spec.md`) and the design package (`docs/design/specs/LL-R2-02-isolated-sandbox.md`)
ask for four things that shape the code:

- the branch store sits behind an interface, so that one implementation can replace the other without any change
  in the domain logic, and the two behave identically under the same test suite (FR-040, SC-015);
- the canonical hash is computed with one implementation for the published base and for every branch, so that the
  two hashes are comparable (FR-010);
- every branch belongs to exactly one owner session, and a session that asks for a branch it does not own gets a
  generic answer that does not disclose that the branch exists (FR-004, FR-005, FR-027);
- the published snapshot is never written, and every visitor of a scenario starts from the same ledger contents (FR-001,
  FR-002).

The repository already holds the pieces that make this possible: the event log and the projector of the simulator,
the canonical hash of `ledgerlens/sim/projector.py`, the account scoping of `ledgerlens/api/accounts.py` and the
canonical session identifier of ADR-015.

## Decision

**The branch layer lives in `ledgerlens/sandbox/`, and the domain logic never writes SQL.** The fork, the owner
check, the reuse rule and the status live in `branch.py`. The persistence lives behind the `BranchStore` protocol
in `store.py`, which has one method per operation and no knowledge of the domain.

**The owner of a branch is the canonical session identifier.** The canonical form of ADR-015 is what is stored,
because a filesystem may ignore the case of a name and two visitors must never share a folder. The identifier of
the branch is opaque: `sb_` followed by twenty four hexadecimal characters drawn from `secrets`, carrying no
session, no scenario and no path.

**Visitor operations take the owner session and refuse branches that belong to someone else.** The
refusal raises the same error as a branch that does not exist, so nothing about the existence of a branch leaks.
The isolation is therefore proven in the data and not only in the path of the domain layer: a store that is asked
for the branch of another visitor returns nothing, whatever the caller does next.

**The base of a branch is the account scoped projection of the published snapshot, and its identity is the
canonical hash.** The hash is the one of `ledgerlens/sim/projector.py`, used for the base and for the branch, so
that a branch rebuilt from the same base and events produces the hash the commit reported (SC-003). PostgreSQL
keeps the published generation immutable. The resolver writes a reference to the account-scoped generation and
computes the canonical hash of the scoped rows.

**PostgreSQL keeps live branch state.** The API uses `PostgresBranchStore` for branch records, ordered events and
command receipts. The import command reads the metadata, event and receipt files directly so PostgreSQL can compare
their original JSON values. The file and PostgreSQL adapters share the branch store contract.

**The published snapshot is read only.** A fork keeps the published generation, its reference and
`data/scenarios.json` intact (SC-004). At revision zero the branch reads the account-scoped base. For a later
revision, the projector applies branch events to temporary PostgreSQL tables in its own database session.

## Alternatives considered

- **The identifier of the branch derived from the session.** It would disclose the owner of the branch in every
  answer and it would collide when a session opens two branches.
- **The byte hash of the scoped file as the base hash.** It moves with the layout of SQLite and with the vacuum,
  so it cannot be compared with a branch rebuilt from its events.
- **The events of the branch in the event log of the published snapshot.** The log of the snapshot is published
  and read only, and writing there would break FR-001.
- **The name of the folder of the branch derived from its identifier.** It would tie the identifier to a
  filesystem layout and would make the isolation depend on the path.
- **A store that knows the owner rule.** It would put a domain rule in the persistence layer and the two
  implementations could drift apart.

## Consequences

- The file-backed store can be tested without a database. Rebuilding a ledger projection requires PostgreSQL.
- The contract test suite is written once and runs against every implementation of the protocol.
- The canonical hash is the identity of a branch; the bytes of a file are not.
- The base snapshot has to be built deterministically before the first fork, which costs one simulation, and the
  result is cached for the life of the process.
- The branch of a session that asks for the branch of another one is refused at the storage layer, so a mistake
  in the domain layer cannot leak the data of a visitor.

## Traceability

| Decision | Behavior | Source |
|---|---|---|
| ADR-018 | Account-scoped base, canonical hash and branch store selection | `ledgerlens/sandbox/snapshot.py:88`, `ledgerlens/sim/projector.py:66`, `ledgerlens/sandbox/factory.py:16` |
