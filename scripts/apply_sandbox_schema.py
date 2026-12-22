#!/usr/bin/env python3
"""Prepare PostgreSQL to store the case simulator's branches, events and command receipts.

Use the product's configured sandbox database or pass a destination for this command.
Exit status 1 means the schema could not be applied.

Usage:

    uv run python scripts/apply_sandbox_schema.py [--database-url URL]
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from typing import NoReturn

from ledgerlens.config import DATABASE_ENV, SANDBOX_DATABASE_ENV, ConfigError, get_settings
from ledgerlens.sandbox.postgres_store import apply_schema


class _SchemaArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        # The default parser includes unmatched argument values in its diagnostic.
        super().error("invalid arguments. See --help for supported options.")


def main(argv: Sequence[str] | None = None) -> int:
    parser = _SchemaArgumentParser(description="Applies the schema of the sandbox store to the database.")
    parser.add_argument(
        "--database-url",
        default=None,
        help=f"database URL (overrides {SANDBOX_DATABASE_ENV} and {DATABASE_ENV})",
    )
    args = parser.parse_args(argv)

    try:
        url = (args.database_url or "").strip() or get_settings().require_sandbox_database_url()
    except ConfigError as exc:
        print(f"apply_sandbox_schema: {exc}", file=sys.stderr)
        return 1

    try:
        tables = apply_schema(url)
    except Exception:
        # Driver errors can include connection parameters.
        print(
            "apply_sandbox_schema: the schema was not applied. Check the database connection and schema setup.",
            file=sys.stderr,
        )
        return 1

    print("sandbox schema applied")
    print("tables: " + ", ".join(tables))
    return 0


if __name__ == "__main__":
    sys.exit(main())
