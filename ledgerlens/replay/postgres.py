"""Store immutable recordings in PostgreSQL for playback without the source files."""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory

import psycopg

from ledgerlens.classic_store import DATABASE_ENV
from ledgerlens.observability.trace_event import SNAPSHOT_PATTERN
from ledgerlens.replay.bundle import (
    MANIFEST_FILE,
    POSTGRES_SNAPSHOT_KIND,
    BundleError,
    BundleManifest,
    read_bundle_files,
    validate_bundle_files,
)


@dataclass(frozen=True)
class StoredRecording:
    """Identify a recording by its manifest hash in the configured database."""

    digest: str
    dsn: str | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if not SNAPSHOT_PATTERN.fullmatch(self.digest):
            raise BundleError("invalid recording digest")


def _connect(dsn: str | None) -> psycopg.Connection:
    """Require an explicit connection string to avoid using the environment's default database."""
    resolved = dsn or os.environ.get(DATABASE_ENV)
    if not resolved:
        raise BundleError(f"set {DATABASE_ENV} to the PostgreSQL connection string")
    return psycopg.connect(resolved)


def _read_files(conn: psycopg.Connection, digest: str) -> dict[str, bytes]:
    row = conn.execute(
        "SELECT manifest, file_names, file_payloads FROM ledgerlens_recording.bundles WHERE digest = %s",
        (digest,),
    ).fetchone()
    if row is None:
        raise BundleError(f"recording not found: {digest}")
    manifest, names, payloads = row
    if hashlib.sha256(manifest).hexdigest() != digest:
        raise BundleError("stored manifest does not match its digest")
    if MANIFEST_FILE in names or len(set(names)) != len(names) or len(names) != len(payloads):
        raise BundleError("invalid stored recording files")
    return {MANIFEST_FILE: manifest, **dict(zip(names, payloads, strict=True))}


def recording_files(source: StoredRecording) -> dict[str, bytes]:
    """Retrieve the original bytes that identify the recording."""
    with _connect(source.dsn) as conn:
        return _read_files(conn, source.digest)


def validated_recording(source: StoredRecording) -> tuple[BundleManifest, dict[str, bytes]]:
    """Verify the manifest and files before returning their original bytes."""
    files = recording_files(source)
    manifest, _ = validate_bundle_files(files)
    return manifest, files


def import_recording(directory: Path, dsn: str | None = None, *, verify_snapshot: bool = False) -> str:
    """Publish a valid bundle once and verify all bytes on subsequent attempts."""
    files = read_bundle_files(directory)
    parsed, _ = validate_bundle_files(files)
    if verify_snapshot:
        from ledgerlens.classic_store import load_document

        with TemporaryDirectory(prefix="ledgerlens-replay-") as temporary:
            reference = snapshot_reference(parsed, Path(temporary) / "account.json", dsn=dsn)
            load_document(reference)
    manifest = files[MANIFEST_FILE]
    digest = hashlib.sha256(manifest).hexdigest()
    names = sorted(files.keys() - {MANIFEST_FILE})
    with _connect(dsn) as conn:
        conn.execute(
            "INSERT INTO ledgerlens_recording.bundles (digest, manifest, file_names, file_payloads) "
            "VALUES (%s, %s, %s, %s) ON CONFLICT (digest) DO NOTHING",
            (digest, manifest, names, [files[name] for name in names]),
        )
        if _read_files(conn, digest) != files:
            raise BundleError(f"stored files do not match the recording: {digest}")
    return digest


def snapshot_reference(manifest: BundleManifest, path: Path, *, dsn: str | None = None) -> Path:
    """Retrieve a verified reference to the ledger generation declared by the manifest."""
    from ledgerlens.classic_store import write_generation_reference, write_legacy_reference

    if dsn is not None and dsn != os.environ.get(DATABASE_ENV):
        raise BundleError("the ledger and the recording must use the same database")
    digest = manifest.snapshot_sha256
    if not isinstance(digest, str) or not SNAPSHOT_PATTERN.fullmatch(digest):
        raise BundleError("recording has no valid ledger snapshot digest")
    if manifest.snapshot_sha256_kind == POSTGRES_SNAPSHOT_KIND:
        return write_generation_reference(digest, path)
    if manifest.snapshot_sha256_kind is not None:
        raise BundleError("unsupported snapshot_sha256_kind")
    return write_legacy_reference(digest, path)
