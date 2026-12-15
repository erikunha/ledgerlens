"""Verify the hosted Space can read its LedgerLens data before startup."""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

import psycopg
from psycopg.conninfo import conninfo_to_dict

from ledgerlens.classic_store import load_document

DATABASE_ENV = "LEDGERLENS_DATABASE_URL"
PROJECT_ENV = "LEDGERLENS_SUPABASE_PROJECT_REF"
PROJECT_REF = re.compile(r"[a-z0-9]{20}")
POOLER_HOST = re.compile(r"aws-[0-9]+-[a-z]{2}(?:-[a-z]+)+-[0-9]+\.pooler\.supabase\.com")
SPACE_ROLE = "ledgerlens_space"
SESSION_PORT = "5432"
POSTGRES = "postgres"
SCHEMES = {POSTGRES, "postgresql"}
SSL_MODE = "sslmode"
SSL_ROOT_CERT = "sslrootcert"
CONNECT_TIMEOUT = "connect_timeout"
APPLICATION_NAME = "application_name"
ALLOWED_OPTIONS = {SSL_MODE, SSL_ROOT_CERT, CONNECT_TIMEOUT, APPLICATION_NAME}
REQUIRED_TLS_OPTIONS = {
    SSL_MODE: "verify-full",
    SSL_ROOT_CERT: "/etc/ssl/certs/ledgerlens-supabase.crt",
}
OPTIONAL_APP = "ledgerlens-space"
POSITIVE_TIMEOUT = re.compile(r"[1-9][0-9]{0,9}")
MAX_TIMEOUT = 2_147_483_647
DEFAULT_TIMEOUT = "10"
OVERRIDES = ("PGHOSTADDR", "PGSERVICE", "PGOPTIONS")
GSS_MODE = "PGGSSENCMODE"
DISABLED = "disable"
LEDGER_REF = Path(__file__).resolve().parents[1] / "data" / "ledger.ref.json"
IDENTITY = """
    SELECT current_user,
           rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls
                    OR session_user <> current_user
    FROM pg_catalog.pg_roles
    WHERE rolname = current_user
"""
RECORDING_GRANTS = """
    SELECT pg_catalog.has_table_privilege('ledgerlens_recording.bundles', 'SELECT'),
           pg_catalog.has_table_privilege(
               'ledgerlens_recording.bundles',
               'INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER, SELECT WITH GRANT OPTION'
           ),
           pg_catalog.has_any_column_privilege(
               'ledgerlens_recording.bundles', 'INSERT, UPDATE, REFERENCES, SELECT WITH GRANT OPTION'
           )
"""
RECORDING = "SELECT 1 FROM ledgerlens_recording.bundles LIMIT 1"
SANDBOX = "SELECT branch_id, generation FROM public.sandbox_branches LIMIT 0"


def _database_url() -> tuple[str, str]:
    project = os.environ.get(PROJECT_ENV, "")
    raw = os.environ.get(DATABASE_ENV, "")
    if (
        not PROJECT_REF.fullmatch(project)
        or any(os.environ.get(key) for key in OVERRIDES)
        or os.environ.get(GSS_MODE, DISABLED) != DISABLED
        or any(ord(character) < 33 for character in raw)
        or "#" in raw
    ):
        raise ValueError

    url = urlsplit(raw)
    if url.scheme not in SCHEMES or url.netloc.count("@") != 1:
        raise ValueError

    pairs = parse_qsl(url.query, keep_blank_values=True, strict_parsing=True)
    options = dict(pairs)
    if len(pairs) != len(options) or options.keys() - ALLOWED_OPTIONS:
        raise ValueError

    params = conninfo_to_dict(raw)
    timeout = params.get(CONNECT_TIMEOUT, DEFAULT_TIMEOUT)
    if (
        not POOLER_HOST.fullmatch(params.get("host", ""))
        or params.get("port") != SESSION_PORT
        or params.get("dbname") != POSTGRES
        or params.get("user") != f"{SPACE_ROLE}.{project}"
        or not params.get("password")
        or any(params.get(key) != value for key, value in REQUIRED_TLS_OPTIONS.items())
        or params.get(APPLICATION_NAME, OPTIONAL_APP) != OPTIONAL_APP
        or not POSITIVE_TIMEOUT.fullmatch(timeout)
        or int(timeout) > MAX_TIMEOUT
    ):
        raise ValueError
    return raw, timeout


def main() -> int:
    """Exit with a fixed summary so credentials and provider errors stay private."""
    try:
        dsn, timeout = _database_url()
    except (ValueError, psycopg.Error):
        print("Space database configuration is invalid.", file=sys.stderr)
        return 1

    try:
        with psycopg.connect(dsn, connect_timeout=timeout, gssencmode=DISABLED) as conn:
            conn.read_only = True
            if conn.execute(IDENTITY).fetchone() != (SPACE_ROLE, False):
                raise ValueError
            if conn.execute(RECORDING_GRANTS).fetchone() != (True, False, False):
                raise ValueError
            if conn.execute(RECORDING).fetchone() is None:
                raise ValueError
            conn.execute(SANDBOX)
        load_document(LEDGER_REF)
    except Exception:
        # Driver and ledger errors can contain credentials, project details or row data.
        print("Space database check failed.", file=sys.stderr)
        return 1

    print("Space database check passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
