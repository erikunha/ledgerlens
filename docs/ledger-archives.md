# Preserve a legacy ledger

The LedgerLens archive stores complete SQLite files under their SHA-256 hashes in
`ledgerlens_archive.legacy_ledgers`. Recovering the same bytes preserves the original file hash
for any proof that refers to it. The archive is available to the database owner. The application
and Supabase Data API roles have no archive privileges.

## Import and verify

1. Apply the repository's archive migration to the selected local Supabase database.
2. Set `LEDGERLENS_ARCHIVE_DSN` with the database owner's connection settings. Use a direct
   loopback address such as `127.0.0.1` and explicitly specify the port, database and user.
   Supply credentials through your local environment.
3. Stop writes to the source and close SQLite connections before importing. The source must be
   a standalone file. A `-wal`, `-shm` or `-journal` sidecar blocks import until the application
   finishes checkpointing or recovery.

Run both commands from the repository root with the locked Python environment.

```bash
uv run --locked --no-sync python scripts/archive_legacy_ledger.py import /path/to/legacy.sqlite3
uv run --locked --no-sync python scripts/archive_legacy_ledger.py verify /path/to/legacy.sqlite3
```

The command opens the source read-only. It checks SQLite integrity and foreign keys, compares the
core tables against the published ledger schema and counts rows in each ordinary user table,
including empty tables. Both published settlement layouts are supported. The older layout omits
`carried_minor`. The archived file keeps its original schema and bytes.

Import stores the bytes and counts together. It reads the saved bytes back and checks their hash
and length before committing. Importing identical bytes again verifies the stored entry. The
`verify` command compares the source with the archive in a read-only transaction.

Keep the `sha256` from the JSON result for recovery. Archive metadata contains the hash, byte
length, row counts, optional label and archive time. Use a generic identifier such as
`--label ledger-1` if you need a label.
Supply the same label on later imports and verifications. An archive with conflicting metadata
causes the command to fail.

## Recover a file

```bash
uv run --locked --no-sync python scripts/archive_legacy_ledger.py restore "$SHA256" --output /path/to/recovered.sqlite3
```

Restore checks the saved hash, length, SQLite integrity and row counts. It publishes the complete
file at a new path with owner-only permissions. The parent directory must already exist and support
hard links. An existing output is left in place. Keep the restored file read-only when using it to
verify a proof against the archived hash.

Each command reads one complete ledger into memory. Use the same selected local database for
import, verification and recovery.
