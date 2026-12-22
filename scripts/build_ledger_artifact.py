#!/usr/bin/env python3
"""Build a ledger artifact from a recording and its PostgreSQL ledger generation."""

from __future__ import annotations

import argparse
import hashlib
import os
import sys
from collections.abc import Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# The command runs offline: it reads the repository and writes a file, and it calls nobody.
os.environ.setdefault("LEDGERLENS_OFFLINE", "1")

sys.path.insert(0, str(ROOT))

from ledgerlens.replay.bundle import BundleError  # noqa: E402
from ledgerlens.replay.ledger_artifact import (  # noqa: E402  (the path is set up before the import)
    LedgerArtifactError,
    build_ledger_artifact,
    write_ledger_artifact,
)
from ledgerlens.replay.postgres import StoredRecording  # noqa: E402

# The canonical bundle of the repository and the folder of the frozen artifacts, beside the folder of the bundle.
DEFAULT_BUNDLE = ROOT / "data" / "eval" / "replay" / "s01"
DEFAULT_OUT = ROOT / "data" / "eval" / "replay" / "ledger"


__all__ = [
    "DEFAULT_BUNDLE",
    "DEFAULT_OUT",
    "build",
    "main",
]


def _sha256(path: Path) -> str:
    """The hash of a file, to identify the ledger the recording read."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build(source: Path | StoredRecording, out_dir: Path) -> Path:
    """Write the artifact after validating the bundle and ledger generation."""
    artifact = build_ledger_artifact(source)
    scenario = str(artifact["scenario"])
    if not scenario or not scenario.isascii() or not scenario.isalnum():
        raise LedgerArtifactError("invalid scenario name for the ledger artifact filename")
    return write_ledger_artifact(out_dir / f"{scenario.lower()}.json", artifact)


def main(argv: Sequence[str] | None = None) -> int:
    """Runs the command and returns the exit code of the answer."""
    parser = argparse.ArgumentParser(description="Produces the frozen artifact of the ledger of a recorded scenario.")
    recording = parser.add_mutually_exclusive_group()
    recording.add_argument("--bundle", type=Path, default=DEFAULT_BUNDLE, help="pasta do bundle")
    recording.add_argument("--digest", help="SHA-256 do manifesto no PostgreSQL")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="folder the frozen artifacts go to")
    args = parser.parse_args(argv)

    try:
        source = StoredRecording(args.digest) if args.digest else args.bundle
        path = build(source, Path(args.out))
    except (BundleError, LedgerArtifactError) as exc:
        print(f"build_ledger_artifact: {exc}", file=sys.stderr)
        return 1

    print(f"artifact written in {path}")
    print(f"sha256 of the artifact: {_sha256(path)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
