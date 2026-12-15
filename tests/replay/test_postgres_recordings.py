"""Verify recorded file identity and playback from PostgreSQL."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import psycopg
import pytest

from ledgerlens.observability.trace_event import InMemoryTraceSink
from ledgerlens.replay.bundle import (
    EVENTS_FILE,
    MANIFEST_FILE,
    POSTGRES_SNAPSHOT_KIND,
    BundleError,
    bundle_digest,
    load_bundle,
    replay,
    write_bundle,
)
from ledgerlens.replay.postgres import StoredRecording, import_recording, recording_files

ROOT = Path(__file__).resolve().parents[2]
CANONICAL = ROOT / "data" / "eval" / "replay" / "s01"
TEST_DSN_ENV = "LEDGERLENS_RECORDINGS_TEST_DSN"


def test_replay_preserves_archived_identity(tmp_path: Path):
    """The historical digest identifies the original bytes and new recordings include the event hash."""
    manifest, events = load_bundle(CANONICAL)
    assert manifest.snapshot_sha256_kind is None
    assert bundle_digest(CANONICAL) == hashlib.sha256((CANONICAL / MANIFEST_FILE).read_bytes()).hexdigest()

    historical = tmp_path / "historical"
    shutil.copytree(CANONICAL, historical)
    manifest_path = historical / MANIFEST_FILE
    rewritten = json.loads(manifest_path.read_bytes())
    rewritten["snapshot_sha256"] = "b" * 64
    manifest_path.write_text(json.dumps(rewritten), encoding="utf-8")
    with pytest.raises(BundleError, match="event snapshot_sha256"):
        load_bundle(historical)

    first = tmp_path / "first"
    second = tmp_path / "second"
    snapshot = "a" * 64
    options = {
        "scenario": manifest.scenario,
        "snapshot_sha256": snapshot,
        "snapshot_sha256_kind": POSTGRES_SNAPSHOT_KIND,
    }
    recorded = [replace(event, snapshot_sha256=snapshot) for event in events]
    write_bundle(first, recorded, **options)
    loaded, played = load_bundle(first)
    assert loaded.snapshot_sha256_kind == POSTGRES_SNAPSHOT_KIND
    assert [event.seq for event in played] == list(range(1, len(events) + 1))

    alternate = [replace(recorded[0], payload={"recording": "alternate"}), *recorded[1:]]
    write_bundle(second, alternate, **options)
    assert loaded.files[EVENTS_FILE] != load_bundle(second)[0].files[EVENTS_FILE]
    assert bundle_digest(first) != bundle_digest(second)
    (first / EVENTS_FILE).write_bytes((second / EVENTS_FILE).read_bytes())
    with pytest.raises(BundleError):
        load_bundle(first)


def test_replay_works_without_original_files(tmp_path: Path):
    """Reading and importing a recording repeatedly preserves every file in the database."""
    dsn = os.environ.get(TEST_DSN_ENV)
    if not dsn:
        pytest.skip(f"set {TEST_DSN_ENV} to a test PostgreSQL database with migrations applied")

    bundle_dir = tmp_path / "recording"
    shutil.copytree(CANONICAL, bundle_dir)
    manifest, events = load_bundle(bundle_dir)
    expected = {name: (bundle_dir / name).read_bytes() for name in [MANIFEST_FILE, *manifest.files]}
    digest = bundle_digest(bundle_dir)
    with ThreadPoolExecutor(max_workers=2) as writers:
        imports = [writers.submit(import_recording, bundle_dir, dsn) for _ in range(2)]
        assert [future.result() for future in imports] == [digest, digest]
    bundle_dir.rename(tmp_path / "unavailable")

    source = StoredRecording(digest, dsn)
    assert bundle_digest(source) == digest
    assert recording_files(source) == expected
    assert load_bundle(source) == (manifest, events)
    assert replay(source, InMemoryTraceSink()) == events

    with psycopg.connect(dsn) as conn:
        assert conn.execute(
            "SELECT has_table_privilege('ledgerlens_recording_reader', 'ledgerlens_recording.bundles', 'SELECT'), "
            "has_table_privilege('ledgerlens_recording_reader', 'ledgerlens_recording.bundles', 'UPDATE'), "
            "has_table_privilege('anon', 'ledgerlens_recording.bundles', 'SELECT')"
        ).fetchone() == (True, False, False)
