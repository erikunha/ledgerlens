"""Provide an isolated PostgreSQL database for each test that needs durable state."""

import os
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

TEST_DATABASE_URL = "LEDGERLENS_TEST_DATABASE_URL"
MIGRATIONS = Path(__file__).resolve().parents[2] / "supabase" / "migrations"


@pytest.fixture(scope="session")
def pg_template():
    base = os.getenv(TEST_DATABASE_URL)
    if not base:
        pytest.skip(f"{TEST_DATABASE_URL} is required for PostgreSQL integration tests")
    from ledgerlens.multiagent.runtime_db import setup_checkpoints

    name = f"ll_template_{uuid4().hex}"
    with psycopg.connect(base, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    try:
        dsn = make_conninfo(base, dbname=name)
        with psycopg.connect(dsn, autocommit=True) as db:
            for migration in sorted(MIGRATIONS.glob("*.sql")):
                db.execute(migration.read_text(encoding="utf-8"))
        setup_checkpoints(dsn)
        yield base, name
    finally:
        with psycopg.connect(base, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


@pytest.fixture
def pg_store(pg_template, monkeypatch):
    base, template = pg_template
    name = f"ll_test_{uuid4().hex}"
    with psycopg.connect(base, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(sql.Identifier(name), sql.Identifier(template)))
    try:
        dsn = make_conninfo(base, dbname=name)
        monkeypatch.setenv("LEDGERLENS_DATABASE_URL", dsn)
        monkeypatch.setenv("SUPABASE_DB_URL", dsn)
        yield dsn
    finally:
        with psycopg.connect(base, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))
