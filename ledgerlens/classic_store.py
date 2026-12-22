"""Expose durable ledgers and run-only projections through scoped PostgreSQL readers."""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from typing import Any
from uuid import uuid4
from weakref import WeakValueDictionary

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from ledgerlens.ledger import (
    CHARGEBACKS,
    CUSTOMERS,
    EVENTS,
    FX,
    MERCHANTS,
    PROJECTOR_STATE,
    REFUNDS,
    SETTLEMENTS,
    TRANSACTIONS,
)

DATABASE_ENV = "LEDGERLENS_DATABASE_URL"
FORMAT = "ledgerlens-postgres-generation-v1"
PRIVATE_FORMAT = "ledgerlens-postgres-private-v1"
SCHEMA = Path(__file__).with_name("sim") / "schema.sql"
KEYS = {
    MERCHANTS: "id",
    CUSTOMERS: "id",
    TRANSACTIONS: "id",
    FX: "id",
    REFUNDS: "id",
    CHARGEBACKS: "id",
    SETTLEMENTS: "id",
    EVENTS: "event_id",
    PROJECTOR_STATE: "name",
}
PAYMENT_TABLES = frozenset(KEYS) - {EVENTS, PROJECTOR_STATE}
IDENTIFIER = re.compile(r"[a-z][a-z0-9_]*")
MAX_REFERENCE_BYTES = 512
DIGEST = re.compile(r"[a-f0-9]{64}")
LEASE_ID = re.compile(r"[a-f0-9]{32}")
INTEGER_OIDS = {20, 21, 23}
PG_TYPES = {"bigint": sql.SQL("bigint"), "text": sql.SQL("text")}
Document = dict[str, dict[str, Any]]


class LedgerReferenceError(psycopg.OperationalError):
    """The requested generation or its reference is unavailable in this project."""


class ProjectionLease:
    """Keep one branch revision available while its run owns this lease."""

    def __init__(self, path: Path, identifier: str, document: Document) -> None:
        self.path = path
        self._identifier = identifier
        self._document: Document | None = document

    def release(self) -> None:
        with _lease_lock:
            _leases.pop(self._identifier, None)
            self._document = None


_lease_lock = Lock()
_leases: WeakValueDictionary[str, ProjectionLease] = WeakValueDictionary()


def _database():
    url = os.environ.get(DATABASE_ENV)
    if not url:
        raise LedgerReferenceError(f"Set {DATABASE_ENV} to the connection for this Supabase project.")
    return psycopg.connect(url, options="-c search_path=pg_temp,pg_catalog")


def create_projection():
    """Create session-owned temporary tables with the simulator constraints."""
    conn = _database()
    try:
        conn.execute(SCHEMA.read_text(encoding="utf-8"))
        conn.commit()
        return conn
    except BaseException:
        conn.close()
        raise


def _canonical(data: Any) -> bytes:
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def document_digest(document: Document) -> str:
    return hashlib.sha256(_canonical(document)).hexdigest()


def read_projection(conn) -> Document:
    """Export the nine relations in stable order, including events and the projector checkpoint."""
    result = {}
    for table, key in KEYS.items():
        stmt = sql.SQL("SELECT * FROM {} ORDER BY {}").format(sql.Identifier(table), sql.Identifier(key))
        cursor = conn.execute(stmt)
        columns = [[col.name, "bigint" if col.type_code in INTEGER_OIDS else "text"] for col in cursor.description]
        names = [col[0] for col in columns]
        rows = [r if isinstance(r, dict) else dict(zip(names, r, strict=True)) for r in cursor]
        result[table] = {"columns": columns, "rows": rows}
    return result


def _validate_columns(columns):
    if set(columns) != KEYS.keys():
        raise LedgerReferenceError("Incomplete ledger catalog.")
    for name, layout in columns.items():
        names = [column for column, _ in layout]
        if KEYS[name] not in names or len(set(names)) != len(names):
            raise LedgerReferenceError("Incompatible ledger columns.")
        for column, kind in layout:
            if not IDENTIFIER.fullmatch(column) or kind not in PG_TYPES:
                raise LedgerReferenceError("Invalid column type or name.")


def store_document(document: Document, *, legacy_digest: str | None = None) -> str:
    """Publish all relations in one transaction so readers observe a complete generation."""
    columns = {name: part["columns"] for name, part in document.items()}
    _validate_columns(columns)
    digest = document_digest(document)
    with _database() as conn:
        new = conn.execute(
            "INSERT INTO ledgerlens_classic.generations VALUES (%s,%s) ON CONFLICT DO NOTHING RETURNING sha256",
            (digest, Jsonb(columns)),
        ).fetchone()
        if new:
            with conn.cursor() as cur:
                cur.executemany(
                    "INSERT INTO ledgerlens_classic.relations VALUES (%s,%s,%s)",
                    [(digest, name, Jsonb(part["rows"])) for name, part in document.items()],
                )
        if legacy_digest:
            # The foreign key requires an archived original whose digest PostgreSQL has verified.
            bound = conn.execute(
                "INSERT INTO ledgerlens_classic.legacy_sources VALUES (%s,%s) ON CONFLICT DO NOTHING "
                "RETURNING generation",
                (legacy_digest, digest),
            ).fetchone()
            if not bound:
                bound = conn.execute(
                    "SELECT generation FROM ledgerlens_classic.legacy_sources WHERE original_sha256=%s",
                    (legacy_digest,),
                ).fetchone()
            if bound != (digest,):
                raise LedgerReferenceError("The archived original is already bound to a different generation.")
    return digest


def _write_reference(digest: str, target: str | Path) -> Path:
    return _write_reference_file({"format": FORMAT, "sha256": digest}, target)


def _write_reference_file(data: dict[str, str], target: str | Path, *, exclusive: bool = False) -> Path:
    path = Path(target)
    path.parent.mkdir(exist_ok=True, parents=True)
    # Publish the complete reference atomically on its own volume.
    with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        name = Path(tmp.name)
        try:
            tmp.write(_canonical(data) + b"\n")
            tmp.flush()
            if exclusive:
                os.link(name, path)
            else:
                os.replace(name, path)
        finally:
            name.unlink(missing_ok=True)
    return path


def publish_document(document: Document, target: str | Path) -> Path:
    return _write_reference(store_document(document), target)


def publish(conn, target: str | Path) -> Path:
    return publish_document(read_projection(conn), target)


def lease_projection(conn, target: str | Path) -> ProjectionLease:
    """Give the run an opaque reference to its verified snapshot."""
    document = read_projection(conn)
    identifier = uuid4().hex
    lease = ProjectionLease(Path(target), identifier, document)
    with _lease_lock:
        _leases[identifier] = lease
    try:
        _write_reference_file({"format": PRIVATE_FORMAT, "lease": identifier}, target, exclusive=True)
    except BaseException:
        lease.release()
        raise
    return lease


def _read_reference(ref: str | Path) -> tuple[str, str]:
    try:
        with Path(ref).open("rb") as file:
            payload = file.read(MAX_REFERENCE_BYTES + 1)
        if len(payload) > MAX_REFERENCE_BYTES:
            raise ValueError
        data = json.loads(payload)
        format_name = data["format"]
        if format_name == FORMAT and DIGEST.fullmatch(data["sha256"]):
            return format_name, data["sha256"]
        if format_name == PRIVATE_FORMAT and LEASE_ID.fullmatch(data["lease"]):
            return format_name, data["lease"]
    except (OSError, KeyError, ValueError, TypeError):
        pass
    raise LedgerReferenceError("Missing or invalid PostgreSQL ledger reference.")


def projection_digest(ref: str | Path) -> str:
    format_name, digest = _read_reference(ref)
    if format_name != FORMAT:
        raise LedgerReferenceError("Private ledger projections have no durable generation.")
    return digest


def _private_document(identifier: str) -> Document:
    with _lease_lock:
        lease = _leases.get(identifier)
        document = None if lease is None else lease._document
    if document is None:
        raise LedgerReferenceError("The private ledger projection has expired.")
    return document


def _columns(conn, digest):
    result = conn.execute(
        "SELECT columns_by_table FROM ledgerlens_classic.generations WHERE sha256=%s", (digest,)
    ).fetchone()
    if not result:
        raise LedgerReferenceError("Unknown generation in this project.")
    _validate_columns(result[0])
    return result[0]


def write_generation_reference(digest: str, path: str | Path) -> Path:
    with _database() as conn:
        _columns(conn, digest)
    return _write_reference(digest, path)


def write_legacy_reference(digest: str, path: str | Path) -> Path:
    with _database() as conn:
        result = conn.execute(
            "SELECT s.generation FROM ledgerlens_classic.legacy_sources s "
            "JOIN ledgerlens_archive.legacy_ledgers a ON a.sha256=s.original_sha256 "
            "WHERE s.original_sha256=%s AND encode(sha256(a.payload),'hex')=%s",
            (digest, digest),
        ).fetchone()
        if not result:
            raise LedgerReferenceError("The historical snapshot is missing or has not been imported.")
    return _write_reference(result[0], path)


def load_document(ref: str | Path) -> Document:
    digest = projection_digest(ref)
    with _database() as conn:
        columns = _columns(conn, digest)
        parts = conn.execute(
            "SELECT relation_name,rows FROM ledgerlens_classic.relations WHERE generation=%s", (digest,)
        )
        document = {table: {"columns": columns[table], "rows": rows} for table, rows in parts}
    if document_digest(document) != digest:
        raise LedgerReferenceError("The generation content does not match its digest.")
    return document


def _record_fields(layout):
    return sql.SQL(", ").join(
        sql.SQL("{} {}").format(sql.Identifier(column), PG_TYPES[kind]) for column, kind in layout
    )


def _select_rows(name, layout, digest):
    return sql.SQL(
        "SELECT r.* FROM ledgerlens_classic.relations AS source, "
        "LATERAL pg_catalog.jsonb_to_recordset(source.rows) AS r({}) "
        "WHERE source.generation={} AND source.relation_name={}"
    ).format(_record_fields(layout), sql.Literal(digest), sql.Literal(name))


def open_projection(ref: str | Path, *, writable: bool = False, named: bool = False, query_only: bool = False):
    """Open a fixed ledger in this session. Agent queries receive seven payment relations."""
    format_name, identifier = _read_reference(ref)
    private = format_name == PRIVATE_FORMAT
    if private and writable:
        raise LedgerReferenceError("Private ledger projections are read-only.")
    document = _private_document(identifier) if private else None
    conn = create_projection() if writable else _database()
    try:
        columns = (
            _columns(conn, identifier)
            if document is None
            else {name: part["columns"] for name, part in document.items()}
        )
        names = [name for name in KEYS if not query_only or name in PAYMENT_TABLES]
        with conn.pipeline():
            for name in names:
                relation = sql.Identifier(name)
                layout = columns[name]
                if document is not None:
                    # Copy only this reader's relations before switching to the query role.
                    stmt = sql.SQL(
                        "CREATE TEMP TABLE {} AS SELECT * FROM pg_catalog.jsonb_to_recordset(%s) AS r({})"
                    ).format(relation, _record_fields(layout))
                    conn.execute(stmt, (Jsonb(document[name]["rows"]),))
                elif writable:
                    rows = _select_rows(name, layout, identifier)
                    fields = sql.SQL(",").join(sql.Identifier(c) for c, _ in layout)
                    override = sql.SQL(" OVERRIDING SYSTEM VALUE ") if name == EVENTS else sql.SQL(" ")
                    conn.execute(sql.SQL("INSERT INTO {} ({})").format(relation, fields) + override + rows)
                else:
                    rows = _select_rows(name, layout, identifier)
                    conn.execute(
                        sql.SQL("CREATE TEMP VIEW {} WITH (security_barrier=true) AS ").format(relation) + rows
                    )
                if not writable:
                    conn.execute(sql.SQL("GRANT SELECT ON {} TO ledgerlens_classic_query").format(relation))
        if writable:
            # Explicit event IDs require advancing the identity sequence before another append.
            conn.execute(
                "SELECT setval(pg_get_serial_sequence('pg_temp.events','event_id'), "
                "COALESCE(max(event_id), 1), max(event_id) IS NOT NULL) FROM events"
            )
        else:
            conn.execute("SET ROLE ledgerlens_classic_query")
        conn.commit()
        if not writable:
            conn.read_only = True
        if named:
            conn.row_factory = dict_row
        return conn
    except BaseException:
        conn.close()
        raise


def open_ledger(db_path: Path | str) -> psycopg.Connection:
    """Open the ledger read-only, with rows accessible by column name."""
    return open_projection(db_path, named=True)


def scoped_reference(ref: str | Path, account: str, kind: str, target: str | Path) -> Path:
    """Collect the records linked to this account in the chosen source generation."""
    digest = projection_digest(ref)
    with _database() as db:
        previous = db.execute(
            "SELECT generation FROM ledgerlens_classic.account_scopes WHERE source=%s AND account=%s",
            (digest, account),
        ).fetchone()
    if previous:
        return _write_reference(previous[0], target)

    owner = "customer_id" if kind == "customer" else "merchant_id"
    document = load_document(ref)

    def retain(table, predicate):
        document[table]["rows"] = [row for row in document[table]["rows"] if predicate(row)]

    retain(TRANSACTIONS, lambda row: row[owner] == account)
    transactions = document[TRANSACTIONS]["rows"]
    ids = {row["id"] for row in transactions}
    for table in (FX, REFUNDS, CHARGEBACKS):
        retain(table, lambda row: row["transaction_id"] in ids)
    merchants = {account} if kind == "merchant" else {row["merchant_id"] for row in transactions}
    customers = {account} if kind == "customer" else {row["customer_id"] for row in transactions}
    retain(MERCHANTS, lambda row: row["id"] in merchants)
    retain(CUSTOMERS, lambda row: row["id"] in customers)
    retain(SETTLEMENTS, lambda row: kind == "merchant" and row["merchant_id"] == account)
    aggregates = {row["id"] for table in PAYMENT_TABLES - {FX} for row in document[table]["rows"]}
    retain(EVENTS, lambda row: row["aggregate_id"] in aggregates)
    scoped = store_document(document)
    with _database() as db:
        db.execute(
            "INSERT INTO ledgerlens_classic.account_scopes VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",
            (digest, account, scoped),
        )
    return _write_reference(scoped, target)
