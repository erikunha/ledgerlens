"""Build the configured PostgreSQL store for case simulator branches and their history.

API and maintenance commands share this factory so they use the same database.
"""

from __future__ import annotations

from ledgerlens.config import Settings, get_settings
from ledgerlens.sandbox.postgres_store import PostgresBranchStore
from ledgerlens.sandbox.store import BranchStore


def build_branch_store(settings: Settings | None = None) -> BranchStore:
    """Build the branch store after verifying that its database is configured."""
    resolved_settings = get_settings() if settings is None else settings
    return PostgresBranchStore(resolved_settings.require_sandbox_database_url())


__all__ = ["build_branch_store"]
