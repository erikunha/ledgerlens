"""Check the PostgreSQL simulator projection against the recorded reference."""

from __future__ import annotations

import hashlib
import json
import os
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

import psycopg
import pytest

from ledgerlens.classic_store import open_projection, projection_digest, publish
from ledgerlens.sim.config import SimConfig
from ledgerlens.sim.events import Event, EventStore
from ledgerlens.sim.pipeline import build_ledger
from ledgerlens.sim.projector import ProjectionError, Projector, canonical_hash, create_database, rebuild_database

EXPECTED_HASH = "aa342e39735acc7a0deb9e7795f41200566e776d3029edb13188a7fe6d1b9b92"
EXPECTED_EVENT_HASH = "be643dfe966d6b0790ddee4b3b08a30bbb7f7e5bf0025846f4f3715610ecb94e"
EXPECTED_EVENTS = 8922
EXPECTED_SCENARIOS = 14
ORDERED_EVENTS = "SELECT event_id, event_uid FROM events ORDER BY event_id"
REFERENCE_MANIFEST = Path(__file__).resolve().parents[2] / "data" / "scenarios.json"


@pytest.fixture(autouse=True)
def local_postgres():
    database_url = os.environ.get("LEDGERLENS_DATABASE_URL")
    if not database_url or urlsplit(database_url).hostname not in {"127.0.0.1", "localhost", "::1"}:
        pytest.skip("Configure LEDGERLENS_DATABASE_URL for the local PostgreSQL test instance.")


def test_classic_projection_matches_reference(tmp_path):
    reference = tmp_path / "ledger.ref.json"
    result = build_ledger(SimConfig(source="sample"), reference)
    with closing(result.conn) as conn:
        expected = json.loads(REFERENCE_MANIFEST.read_text(encoding="utf-8"))
        assert result.manifest == expected
        assert canonical_hash(conn) == EXPECTED_HASH
        assert len(result.manifest["scenarios"]) == EXPECTED_SCENARIOS
        ordered_events = conn.execute(ORDERED_EVENTS).fetchall()
        assert len(ordered_events) == EXPECTED_EVENTS
        fingerprint = hashlib.sha256(
            "".join(f"{event_id}:{uid}\n" for event_id, uid in ordered_events).encode()
        ).hexdigest()
        assert fingerprint == EXPECTED_EVENT_HASH
        assert conn.execute("SELECT pg_backend_pid()").fetchone()[0] > 0
    with closing(open_projection(reference)) as published:
        assert canonical_hash(published) == EXPECTED_HASH
        assert published.execute(ORDERED_EVENTS).fetchall() == ordered_events


def customer(customer_id: str, occurred_at: str) -> Event:
    return Event(
        "customer.created",
        "customer",
        customer_id,
        occurred_at,
        {"display_name": "Cliente", "country": "BR", "billing_currency": "BRL"},
        "synthetic",
    )


def test_reference_keeps_previous_generation_after_publish_failure(tmp_path, monkeypatch):
    reference = tmp_path / "ledger.ref.json"
    with closing(create_database()) as conn:
        projector = Projector(conn)
        projector.ingest([customer("C-0001", "2026-10-01T00:00:00Z")])
        publish(conn, reference)
        original = reference.read_bytes()
        projector.ingest([customer("C-0002", "2026-10-02T00:00:00Z")])

        def interrupt_rename(source, destination):
            raise OSError("interrupted rename")

        with monkeypatch.context() as interrupted:
            interrupted.setattr(os, "replace", interrupt_rename)
            with pytest.raises(OSError, match="interrupted rename"):
                publish(conn, reference)
        assert reference.read_bytes() == original
        with closing(open_projection(reference)) as previous:
            assert previous.execute("SELECT id FROM customers").fetchall() == [("C-0001",)]

        publish(conn, reference)
        current = projection_digest(reference)
        assert reference.read_bytes() != original
        assert projection_digest(publish(conn, reference)) == current
        with closing(open_projection(reference)) as retried:
            assert retried.execute("SELECT id FROM customers ORDER BY id").fetchall() == [("C-0001",), ("C-0002",)]


def test_postgres_replay_preserves_event_order():
    late = customer("C-0002", "2026-10-05T00:00:00Z")
    early = customer("C-0001", "2026-10-01T00:00:00Z")
    with closing(create_database()) as conn:
        appended = Projector(conn).ingest([late, late, early])
        assert (appended.appended, appended.duplicates) == (2, 1)
        actual = conn.execute("SELECT event_id, event_uid FROM events WHERE event_id > %s ORDER BY event_id", (0,))
        # IDs preserve ingestion order across gaps and earlier event timestamps.
        assert actual.fetchall() == [(1, late.event_uid), (3, early.event_uid)]
        with closing(rebuild_database(conn)) as rebuilt:
            ordered_uids = [stored.event.event_uid for stored in EventStore(rebuilt).read()]
            assert ordered_uids == [late.event_uid, early.event_uid]
            assert canonical_hash(rebuilt) == canonical_hash(conn)
            assert Projector(rebuilt).project_pending() == 0


def test_postgres_append_only_and_failed_projection_are_atomic():
    start = customer("C-0001", "2026-10-01T00:00:00Z")
    invalid = customer("INVALIDO", "2026-10-02T00:00:00Z")
    next_customer = customer("C-0002", "2026-10-03T00:00:00Z")
    with closing(create_database()) as conn:
        projector = Projector(conn)
        projector.ingest([start])
        with pytest.raises(ProjectionError, match="INVALIDO"):
            projector.ingest([next_customer, invalid])
        assert conn.execute("SELECT id FROM customers ORDER BY id").fetchall() == [("C-0001",)]
        assert conn.execute("SELECT last_event_id FROM projector_state").fetchone() == (1,)
        assert EventStore(conn).count() == 1
        assert projector.ingest([next_customer]).appended == 1

        for statement in ("UPDATE events SET origin = 'other'", "DELETE FROM events", "TRUNCATE events"):
            with pytest.raises(psycopg.DatabaseError, match="append-only"), conn.transaction():
                conn.execute(statement)
        assert EventStore(conn).count() == 2
        following = customer("C-0003", "2026-10-04T00:00:00Z")
        lenient = Projector(conn, strict=False)
        assert lenient.ingest([invalid, following]).appended == 2
        assert len(lenient.errors) == 1 and lenient.errors[0].event_uid == invalid.event_uid
        ids = conn.execute("SELECT id FROM customers ORDER BY id").fetchall()
        assert ids == [("C-0001",), ("C-0002",), ("C-0003",)]
        assert lenient.project_pending() == 0
