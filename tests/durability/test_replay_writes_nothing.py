"""Replaying either copy of a recording preserves the published PostgreSQL ledger."""

from pathlib import Path

from ledgerlens.classic_store import document_digest, load_document, projection_digest
from ledgerlens.observability.trace_event import InMemoryTraceSink
from ledgerlens.replay.bundle import bundle_digest, replay
from ledgerlens.replay.postgres import StoredRecording

DATA = Path(__file__).resolve().parents[2] / "data"
BUNDLE = DATA / "eval" / "replay" / "s01"
LEDGER = DATA / "ledger.ref.json"


def test_a_replay_of_a_published_bundle_writes_nothing() -> None:
    """Compare both event streams and verify the stored rows against the original generation."""
    before = projection_digest(LEDGER)
    source_events = replay(BUNDLE, InMemoryTraceSink())
    stored_events = replay(StoredRecording(bundle_digest(BUNDLE)), InMemoryTraceSink())

    assert source_events and stored_events == source_events
    assert projection_digest(LEDGER) == before
    assert document_digest(load_document(LEDGER)) == before
