"""Import recordings into PostgreSQL and replay original events by manifest hash."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import psycopg

from ledgerlens.classic_store import DATABASE_ENV, LedgerReferenceError
from ledgerlens.replay.bundle import EVENTS_FILE, MANIFEST_FILE, BundleError, validate_bundle_files
from ledgerlens.replay.postgres import StoredRecording, import_recording, recording_files

ROOT = Path(__file__).resolve().parents[1]
SYNC = "sync"
PLAY = "play"
CATALOGS = ("replay", "replay-real")


def _catalog_bundles() -> list[Path]:
    """Find recordings in the project's catalogs."""
    eval_root = ROOT / "data" / "eval"
    return sorted(
        manifest.parent
        for catalog in CATALOGS
        for manifest in (eval_root / catalog).glob(f"*/{MANIFEST_FILE}")
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=f"Store and replay recordings in PostgreSQL. Set {DATABASE_ENV}.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    sync = commands.add_parser(SYNC, help="Import each recording once and print its manifest hash")
    sync.add_argument(
        "bundles", type=Path, nargs="*", help="Bundle directories. Defaults to the project's catalogs"
    )
    play = commands.add_parser(PLAY, help="Write the original JSONL events to standard output")
    play.add_argument("digest", help="Manifest SHA-256 printed by the sync command")
    args = parser.parse_args(argv)

    try:
        if args.command == SYNC:
            bundles = args.bundles or _catalog_bundles()
            if not bundles:
                raise BundleError("no recordings available to import")
            for directory in bundles:
                label = directory.relative_to(ROOT) if directory.is_relative_to(ROOT) else directory
                print(f"{import_recording(directory, verify_snapshot=True)}  {label}")
            return 0

        files = recording_files(StoredRecording(args.digest))
        validate_bundle_files(files)
        sys.stdout.buffer.write(files[EVENTS_FILE])
    except (BundleError, LedgerReferenceError) as exc:
        print(f"replay_store: {exc}", file=sys.stderr)
        return 1
    except psycopg.Error as exc:
        print(f"replay_store: PostgreSQL operation failed ({type(exc).__name__})", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
