"""Load the verifiable source snapshots of the published synthetic recordings into PostgreSQL."""

from __future__ import annotations

import base64
import gzip
import hashlib
import json
import os
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

from ledgerlens.classic_store import DATABASE_ENV, document_digest, store_document

DATA = Path(__file__).resolve().parents[1] / "data" / "eval"
CATALOGS = ("replay", "replay-real")
FIXTURE = "recording-snapshots.json.gz"


def seed() -> int:
    """Verify both digests before binding an archived original to its ledger generation."""
    required = {
        manifest["snapshot_sha256"]
        for catalog in CATALOGS
        for path in (DATA / catalog).glob("*/manifest.json")
        if (manifest := json.loads(path.read_bytes())).get("snapshot_sha256_kind") is None
    }
    with gzip.open(DATA / FIXTURE, "rt", encoding="utf-8") as stream:
        snapshots = json.load(stream)
    if snapshots.keys() != required:
        raise ValueError("snapshot fixture differs from the published recording catalogs")
    with psycopg.connect(os.environ[DATABASE_ENV]) as conn:
        for original, snapshot in snapshots.items():
            payload = base64.b64decode(snapshot["original"], validate=True)
            doc = snapshot["relations"]
            if hashlib.sha256(payload).hexdigest() != original or document_digest(doc) != snapshot["generation"]:
                raise ValueError("recording snapshot digest mismatch")
            counts = {table: len(part["rows"]) for table, part in doc.items()}
            with conn.transaction():
                conn.execute(
                    "INSERT INTO ledgerlens_archive.legacy_ledgers(sha256,payload,byte_length,table_counts) "
                    "VALUES (%s,%s,%s,%s) ON CONFLICT (sha256) DO NOTHING",
                    (original, payload, len(payload), Jsonb(counts)),
                )
            store_document(doc, legacy_digest=original)
    return len(snapshots)


if __name__ == "__main__":
    print(seed())
