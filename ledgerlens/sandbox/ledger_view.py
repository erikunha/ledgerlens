"""Lease a verified branch revision so the live run can read it in PostgreSQL."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from ledgerlens.classic_store import ProjectionLease, lease_projection
from ledgerlens.sandbox.projector import ProjectedState

# The codes of the two refusals of the reader of the ledger. They are the codes the live facade already publishes for
# the same two cases, so the domain and the facade cannot disagree about what a refusal is, and they carry the shape
# of the other refusals of the sandbox, which have a code and a message.
CODE_ACCOUNT_MISMATCH = "ACCOUNT_MISMATCH"
CODE_REVISION_MOVED = "REVISION_MOVED"

__all__ = [
    "CODE_ACCOUNT_MISMATCH",
    "CODE_REVISION_MOVED",
    "LedgerAccountMismatch",
    "LedgerRevisionMoved",
    "LedgerView",
    "materialize",
]


class LedgerAccountMismatch(Exception):
    """The account of the request is not the account of the branch.

    Why the refusal exists: the branch holds the rows of one account and the counterparties of its transactions, and a
    request that names another account is a request about records the visitor does not own. The layer of the sandbox
    answers the same case with `BranchNotFound`, but the live facade has to tell the visitor that the request is wrong
    (ADR-038).

    Why the refusal carries a code and a message: every other refusal of the sandbox carries them, so a caller can
    answer a refusal of the reader of the ledger the way it answers the others.
    """

    code = CODE_ACCOUNT_MISMATCH

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class LedgerRevisionMoved(Exception):
    """The revision of the branch moved away from the revision the request expected.

    Why the refusal exists: the request carries the revision the visitor was looking at. A run that answers about a
    state the visitor never saw is a run that answers a question nobody asked.

    Why the refusal carries a code and a message: every other refusal of the sandbox carries them, so a caller can
    answer a refusal of the reader of the ledger the way it answers the others.
    """

    code = CODE_REVISION_MOVED

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


@dataclass(frozen=True)
class LedgerView:
    """The ledger reference and metadata for one visitor and one branch revision.

    Why the fields are here and not only the path: the run has to name the ledger it read. The branch says which
    branch, the revision says at which state and the canonical hash proves which state it was.
    """

    path: Path
    account_id: str
    branch_id: str
    revision: int
    canonical_hash: str
    lease: ProjectionLease | None = field(default=None, repr=False, compare=False)


def materialize(state: ProjectedState, target: Path | str) -> ProjectionLease:
    """Keep a consistent projection available until the run releases it."""
    return lease_projection(state.conn, target)
