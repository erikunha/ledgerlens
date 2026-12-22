"""Conecta ao esquema privado e prepara os checkpoints com `python -m ledgerlens.multiagent.runtime_db`."""

from __future__ import annotations

import os
import socket
from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from psycopg.conninfo import conninfo_to_dict
from psycopg.pq import TransactionStatus
from psycopg.rows import DictRow, dict_row

DATABASE_URL = "LEDGERLENS_DATABASE_URL"
AUDIT_DATABASE_URL = "LEDGERLENS_AUDIT_DATABASE_URL"
RUNTIME_SCHEMA = "ledgerlens_runtime"
CHECKPOINT_SETUP_LOCK = "ledgerlens_runtime:checkpoint_setup"
_DEFAULT_READ_CONNECT_TIMEOUT = 5
_DISABLED_CONNECT_TIMEOUT = 0
_CONNECT_TIMEOUT_PARAMETER = "connect_timeout"
_HOST_PARAMETER = "host"
_HOST_ADDRESS_PARAMETER = "hostaddr"
_HOST_ADDRESS_ENV = "PGHOSTADDR"
_SSLMODE_PARAMETER = "sslmode"
_VERIFY_FULL = "verify-full"
_HOST_SEPARATOR = ","
_LOCALHOST = "localhost"
_LOOPBACK_ADDRESSES = {"127.0.0.1", "::1"}
_LOOPBACK_HOSTS = _LOOPBACK_ADDRESSES | {_LOCALHOST}


def runtime_dsn(dsn: str | None = None) -> str:
    value = os.getenv(DATABASE_URL) if dsn is None else dsn
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{DATABASE_URL} obrigatoria")
    return value


def _loopback_address_options(parameters: dict[str, str]) -> tuple[bool, dict[str, str]]:
    host = parameters.get(_HOST_PARAMETER)
    if host not in _LOOPBACK_HOSTS:
        return False, {}
    # Libpq can use an explicit or inherited hostaddr instead of the named host.
    address = parameters.get(_HOST_ADDRESS_PARAMETER, os.getenv(_HOST_ADDRESS_ENV))
    if address or host != _LOCALHOST:
        return not address or address in _LOOPBACK_ADDRESSES, {}

    try:
        results = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
    except OSError:
        return False, {}
    addresses = [sockaddr[0] for _, _, _, _, sockaddr in results]
    if not addresses or any(address not in _LOOPBACK_ADDRESSES for address in addresses):
        return False, {}
    # Psycopg pairs hosts with addresses. Keep the name for TLS verification.
    return True, {
        _HOST_PARAMETER: _HOST_SEPARATOR.join(_LOCALHOST for _ in addresses),
        _HOST_ADDRESS_PARAMETER: _HOST_SEPARATOR.join(addresses),
    }


def _read_connect_timeout(parameters: dict[str, str], *, loopback: bool) -> int:
    timeout = parameters.get(_CONNECT_TIMEOUT_PARAMETER)
    if timeout is None or not loopback:
        return _DEFAULT_READ_CONNECT_TIMEOUT

    if timeout.isascii() and timeout.isdecimal():
        seconds = int(timeout)
        if seconds > _DISABLED_CONNECT_TIMEOUT:
            return seconds
    raise ValueError("connect_timeout must be a positive integer")


def reader_connection_options(dsn: str, *, require_tls: bool | None = False) -> dict[str, str | int]:
    """Build the settings used by a PostgreSQL reader for its actual destination."""
    parameters = conninfo_to_dict(dsn)
    loopback, addresses = _loopback_address_options(parameters)
    options: dict[str, str | int] = {
        **addresses,
        _CONNECT_TIMEOUT_PARAMETER: _read_connect_timeout(parameters, loopback=loopback),
    }
    if require_tls or (require_tls is None and not loopback):
        options[_SSLMODE_PARAMETER] = _VERIFY_FULL
    return options


class RuntimeSchemaUnavailable(RuntimeError):
    """The connection cannot use the operational schema for this deployment."""


def configure_runtime(conn: psycopg.Connection) -> None:
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("conexao_operacional_ocupada")
    conn.autocommit = True
    conn.row_factory = dict_row
    # Explicitly place temporary tables last so they cannot shadow operational tables.
    conn.execute("SET search_path TO ledgerlens_runtime, pg_temp")
    if conn.execute("SELECT current_schema() AS name").fetchone()["name"] != RUNTIME_SCHEMA:
        raise RuntimeSchemaUnavailable("schema_operacional_indisponivel")


@contextmanager
def connect_runtime(dsn: str | None = None) -> Iterator[psycopg.Connection[DictRow]]:
    with psycopg.connect(runtime_dsn(dsn), prepare_threshold=0, row_factory=dict_row) as conn:
        configure_runtime(conn)
        yield conn


def setup_checkpoints(dsn: str | None = None) -> None:
    """Apply the LangGraph migrations with the database owner during provisioning."""
    from langgraph.checkpoint.postgres import PostgresSaver

    with connect_runtime(dsn) as conn:
        # Some saver migrations run concurrently built indexes and require autocommit.
        conn.execute("SELECT pg_advisory_lock(hashtextextended(%s, 0))", (CHECKPOINT_SETUP_LOCK,))
        PostgresSaver(conn).setup()
        with conn.transaction():
            conn.execute(
                "REVOKE ALL ON checkpoint_migrations, checkpoints, checkpoint_blobs, checkpoint_writes FROM PUBLIC"
            )
            conn.execute(
                "GRANT SELECT, INSERT, UPDATE ON checkpoints, checkpoint_blobs, checkpoint_writes "
                "TO ledgerlens_supervisor"
            )


def checkpoint_usage(run_ids: list[str]) -> dict[str, int]:
    """Measure checkpoint data for the supplied run IDs."""
    if not run_ids or any(not run_id.strip() for run_id in run_ids) or len(set(run_ids)) != len(run_ids):
        raise ValueError("amostra_de_checkpoints_invalida")
    with connect_runtime() as conn:
        totals = conn.execute(
            """
            WITH sample AS (
                SELECT run FROM investigation WHERE run = ANY(%s::text[])
            ), checkpoint_totals AS (
                SELECT thread_id, count(*) AS checkpoints, sum(pg_column_size(checkpoint)) AS bytes_json
                FROM checkpoints JOIN sample ON sample.run = checkpoints.thread_id
                GROUP BY thread_id
            ), blob_totals AS (
                SELECT thread_id, sum(octet_length(blob)) AS bytes_blobs
                FROM checkpoint_blobs JOIN sample ON sample.run = checkpoint_blobs.thread_id
                GROUP BY thread_id
            )
            SELECT count(*) AS execucoes, sum(checkpoints)::bigint AS checkpoints,
                   sum(bytes_json)::bigint AS bytes_json, coalesce(sum(bytes_blobs), 0)::bigint AS bytes_blobs
            FROM checkpoint_totals LEFT JOIN blob_totals USING (thread_id)
            """,
            (run_ids,),
        ).fetchone()
    if totals["execucoes"] != len(run_ids):
        raise ValueError("amostra_sem_checkpoint")
    return totals


if __name__ == "__main__":
    setup_checkpoints()
