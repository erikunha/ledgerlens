"""Build PostgreSQL ledger generations for test scenarios."""

from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from ledgerlens.classic_store import KEYS, load_document, open_projection, publish, publish_document
from ledgerlens.sandbox.snapshot import BaseSnapshot
from ledgerlens.sim.projector import canonical_hash


def fixture_relation(
    columns: Sequence[str], *rows: dict[str, Any], integers: Sequence[str] = ()
) -> dict[str, Any]:
    return {
        "columns": [[name, "bigint" if name in integers else "text"] for name in columns],
        "rows": list(rows),
    }


def publish_fixture(path: Path, **relations: dict[str, Any]) -> Path:
    """Publish minimal relations using only data provided by the test."""
    document = {
        table: fixture_relation([key], integers=[key] if table == "events" else ())
        for table, key in KEYS.items()
    }
    return publish_document({**document, **relations}, path)


def settlement_with_wrong_total(source: Path, target: Path, settlement_id: str, column: str) -> Path:
    """Give the verifier a settlement whose amounts fail the balance check."""
    document = load_document(source)
    settlement = next(row for row in document["settlements"]["rows"] if row["id"] == settlement_id)
    settlement[column] += 1
    return publish_document(document, target)



def branch_base_with(base: BaseSnapshot, folder: Path, statements: list[str]) -> BaseSnapshot:
    """Publish a separate generation with the rows needed to test the mutation."""
    with open_projection(base.db_path, writable=True) as connection:
        for statement in statements:
            assert connection.execute(statement).rowcount == 1
        digest = canonical_hash(connection)
        target = publish(connection, folder / "base.ref.json")
    return replace(base, db_path=target, canonical_hash=digest)
