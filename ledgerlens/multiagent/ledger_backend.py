"""Read the synthetic ledger from Supabase and verify its profile and account."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from typing import Any

from psycopg import Error, connect

from ledgerlens.ledger import CHARGEBACKS, EVENTS, FX, REFUNDS, SETTLEMENTS, TRANSACTIONS, account_kind
from ledgerlens.multiagent.profile import Profile, load_profile
from ledgerlens.multiagent.runtime_db import reader_connection_options, runtime_dsn

_UNAVAILABLE = "The account ledger is unavailable."
_INCOMPATIBLE = "The account ledger does not match the approved profile."
_READ = "SELECT ledgerlens_ledger.read_snapshot(%s, %s)"
_OWNER_FIELDS = {"customer": "customer_id", "merchant": "merchant_id"}
_TRANSACTION_ID = "transaction_id"
_ID = "id"
_AGGREGATE_ID = "aggregate_id"
_EVENT_FIELDS = ("event_id", "occurred_at", "type", "aggregate_type", _AGGREGATE_ID)
_RELATED_DATASETS = (REFUNDS, FX, CHARGEBACKS)
_EVENT_AGGREGATES = (TRANSACTIONS, REFUNDS, CHARGEBACKS)
_DESCENDING_FIELDS = {TRANSACTIONS: "created_at", REFUNDS: "created_at", FX: "applied_at", CHARGEBACKS: "opened_at"}


class LedgerBackendError(RuntimeError):
    """Report unavailable ledger data or a mismatch with the approved profile."""


class LedgerSnapshot:
    """Expose only the permitted ledger fields for one account."""

    def __init__(self, payload: dict[str, list[dict[str, Any]]]) -> None:
        self._payload = payload

    def rows(self, dataset: str, record_id: str | None = None) -> list[dict[str, Any]]:
        rows = self._payload[dataset]
        if record_id is None:
            return [dict(row) for row in rows]
        if dataset == EVENTS:
            aggregates = {record_id}
            for related in (REFUNDS, CHARGEBACKS):
                aggregates.update(row[_ID] for row in self._payload[related] if row[_TRANSACTION_ID] == record_id)
            return [dict(row) for row in rows if row[_AGGREGATE_ID] in aggregates]
        field = _TRANSACTION_ID if dataset in _RELATED_DATASETS else _ID
        return [dict(row) for row in rows if row[field] == record_id]


LedgerReader = Callable[[Profile, str], LedgerSnapshot]


def _scope(profile: Profile, account_id: str) -> dict[str, list[dict[str, Any]]]:
    owner = _OWNER_FIELDS[account_kind(account_id)]
    ledger = profile.ledger_records()
    transactions = [row for row in ledger[TRANSACTIONS] if row[owner] == account_id]
    transaction_ids = {row[_ID] for row in transactions}
    for row in transactions:
        row.pop("origin")
    scoped = {TRANSACTIONS: transactions, SETTLEMENTS: []}
    for dataset in _RELATED_DATASETS:
        scoped[dataset] = [row for row in ledger[dataset] if row[_TRANSACTION_ID] in transaction_ids]
    for dataset, field in _DESCENDING_FIELDS.items():
        # Stable sorting keeps IDs ascending when dates are equal.
        scoped[dataset].sort(key=lambda row: row[_ID])
        scoped[dataset].sort(key=lambda row: row[field], reverse=True)
    aggregate_ids = {row[_ID] for dataset in _EVENT_AGGREGATES for row in scoped[dataset]}
    scoped[EVENTS] = sorted(
        ({key: row[key] for key in _EVENT_FIELDS} for row in ledger[EVENTS] if row[_AGGREGATE_ID] in aggregate_ids),
        key=lambda row: (row["occurred_at"], row["event_id"]),
    )
    return scoped


def _canonical(payload: Any) -> bytes:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def profile_ledger_reader(profile: Profile, account_id: str) -> LedgerSnapshot:
    """Read immutable profile records when a test explicitly injects this reader."""
    return LedgerSnapshot(_scope(profile, account_id))


def read_postgres_ledger(profile: Profile, account_id: str) -> LedgerSnapshot:
    """Read one account from PostgreSQL and verify it against the approved profile."""
    try:
        dsn = runtime_dsn()
        with connect(dsn, **reader_connection_options(dsn)) as conn:
            (payload,) = conn.execute(_READ, (profile.identity, account_id)).fetchone()
    except (Error, ValueError):
        raise LedgerBackendError(_UNAVAILABLE) from None
    approved = hashlib.sha256(_canonical(_scope(profile, account_id))).digest()
    if hashlib.sha256(_canonical(payload)).digest() != approved:
        raise LedgerBackendError(_INCOMPATIBLE)
    return LedgerSnapshot(payload)


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def render_ledger_seed(profile: Profile) -> str:
    """Generate the SQL seed from the verified profile."""
    profile_id = _literal(profile.identity)
    rows = []
    for account_id in sorted(profile.accounts):
        snapshot = _literal(_canonical(_scope(profile, account_id)).decode())
        rows.append(f"    ({profile_id}, {_literal(account_id)}, {snapshot}::jsonb)")
    values = ",\n".join(rows)
    return (
        f"DELETE FROM ledgerlens_ledger.snapshots WHERE profile_id = {profile_id};\n\n"
        "INSERT INTO ledgerlens_ledger.snapshots (profile_id, account_id, payload)\nVALUES\n"
        f"{values};\n"
    )


if __name__ == "__main__":
    print(render_ledger_seed(load_profile()), end="")
