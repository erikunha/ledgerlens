"""Exercise the opt-in provider launcher without contacting a provider."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from psycopg.conninfo import conninfo_to_dict

from scripts import provider_demo

PROJECT = "abcdefghijklmnopqrst"
OTHER_PROJECT = "zyxwvutsrqponmlkjihg"
PASSWORD = "test%3Apassword"
TRACE_KEY = "test-trace-key"
SCHEME = "postgresql"
DIRECT = f"{SCHEME}://postgres:{PASSWORD}@db.{PROJECT}.supabase.co:5432/postgres"
POOLED = f"{SCHEME}://postgres.{PROJECT}:{PASSWORD}@aws-0-sa-east-1.pooler.supabase.com:5432/postgres"
OPTIONS = "?sslmode=verify-full&sslrootcert=%2Ftest%2Fsupabase-ca.crt"


def configuration(dsn: str = DIRECT + OPTIONS) -> dict[str, str]:
    return {"LEDGERLENS_SUPABASE_PROJECT_REF": PROJECT, "LEDGERLENS_DATABASE_URL": dsn}


@pytest.mark.parametrize("dsn", (DIRECT, POOLED))
def test_direct_and_session_pooler_use_verified_tls(dsn):
    env = provider_demo.build_environment(configuration(dsn + OPTIONS))
    parameters = conninfo_to_dict(env["LEDGERLENS_DATABASE_URL"])

    assert parameters["host"] == dsn.split("@")[1].split(":")[0]
    assert parameters["user"] == ("postgres" if dsn == DIRECT else f"postgres.{PROJECT}")
    assert parameters["password"] == "test:password"
    assert parameters["port"] == "5432"
    assert parameters["dbname"] == "postgres"
    assert parameters["sslmode"] == "verify-full"
    assert parameters["sslrootcert"] == "/test/supabase-ca.crt"
    assert int(parameters["connect_timeout"]) > 0
    assert env["SUPABASE_DB_URL"] == env["LEDGERLENS_DATABASE_URL"]


@pytest.mark.parametrize(
    "dsn",
    (
        DIRECT.replace(PROJECT, OTHER_PROJECT) + OPTIONS,
        POOLED.replace(PROJECT, OTHER_PROJECT) + OPTIONS,
        POOLED.replace(":5432", ":6543") + OPTIONS,
        DIRECT.replace(f"db.{PROJECT}.supabase.co", "example.org") + OPTIONS,
        DIRECT.replace("supabase.co", "supabase.co.example.org") + OPTIONS,
        DIRECT.replace(":5432/postgres", ":5432/customer") + OPTIONS,
        DIRECT.replace(f":{PASSWORD}@", "@") + OPTIONS,
        DIRECT + OPTIONS.replace("verify-full", "require"),
        DIRECT + "?sslmode=verify-full",
        DIRECT + OPTIONS + "&hostaddr=192.0.2.1",
        DIRECT + OPTIONS + "&service=other",
        DIRECT + OPTIONS + f"&host=db.{OTHER_PROJECT}.supabase.co",
        DIRECT + OPTIONS + "&sslmode=disable",
    ),
)
def test_rejects_ambiguous_or_unverified_database_targets_without_echo(dsn):
    with pytest.raises(provider_demo.DemoError) as error:
        provider_demo.build_environment(configuration(dsn))

    assert PASSWORD not in str(error.value)
    assert f"{SCHEME}://" not in str(error.value)


@pytest.mark.parametrize("project", ("", "bad-project-ref"))
def test_requires_an_explicit_project_ref(project):
    values = {**configuration(), "LEDGERLENS_SUPABASE_PROJECT_REF": project}
    with pytest.raises(provider_demo.DemoError, match="LEDGERLENS_SUPABASE_PROJECT_REF"):
        provider_demo.build_environment(values)


def test_child_environment_ignores_ambient_db_model_and_tracing_settings():
    values = {
        **configuration(),
        "LEDGERLENS_ENV_FILE": "/path/to/example.env",
        "LEDGERLENS_SANDBOX_DATABASE_URL": "unrelated-dsn",
        "SUPABASE_DB_URL": "unrelated-dsn",
        "PGHOSTADDR": "192.0.2.1",
        "PGSERVICE": "other",
        "OPENAI_API_KEY": "unrelated-key",
        "LANGSMITH_API_KEY": "unrelated-key",
        "LANGSMITH_ENDPOINT": "https://example.org",
        "LANGSMITH_TRACING": "true",
        "LANGSMITH_TRACING_V2": "true",
        "LANGCHAIN_TRACING_V2": "true",
    }
    env = provider_demo.build_environment(values)

    assert env["LEDGERLENS_ENV_FILE"] == "/dev/null"
    assert env["LEDGERLENS_OFFLINE"] == "0"
    assert env["LANGSMITH_TRACING"] == "false"
    assert env["LANGSMITH_TRACING_V2"] == "false"
    assert env["LANGCHAIN_TRACING_V2"] == "false"
    assert env["SUPABASE_DB_URL"] == env["LEDGERLENS_DATABASE_URL"]
    assert env.keys().isdisjoint(
        {
            "PGHOSTADDR", "PGSERVICE", "OPENAI_API_KEY", "LANGSMITH_API_KEY", "LANGSMITH_ENDPOINT",
            "LEDGERLENS_SANDBOX_DATABASE_URL",
        }
    )
    assert PROJECT in env["LEDGERLENS_RUNTIME_DIR"]


@pytest.mark.parametrize("key", ("LEDGERLENS_TRACE_KEY", "LEDGERLENS_TRACE_PROJECT"))
def test_rejects_a_partial_trace_opt_in(key):
    with pytest.raises(provider_demo.DemoError, match="LEDGERLENS_TRACE"):
        provider_demo.build_environment({**configuration(), key: "explicit-value"})


@pytest.mark.parametrize(
    ("mode", "with_trace", "expected"),
    (
        ("prepare", True, ("prepare", "check")),
        ("check", False, ("check",)),
        ("check", True, ("check", "trace")),
        ("serve", True, ("check", "serve")),
    ),
)
def test_launch_modes_confine_writes_and_keep_provider_values_out_of_argv(
    monkeypatch, mode, with_trace, expected,
):
    values = configuration()
    if with_trace:
        values.update(LEDGERLENS_TRACE_KEY=TRACE_KEY, LEDGERLENS_TRACE_PROJECT="custom-project")
    jobs = []

    def run(command, env, *, label):
        joined_args = " ".join(command)
        assert command[0] == sys.executable
        assert TRACE_KEY not in joined_args
        assert "test:password" not in joined_args
        if "prepare_database" in joined_args:
            assert "PGOPTIONS" not in env
            assert "LEDGERLENS_TRACE_KEY" not in env
            jobs.append("prepare")
        elif "check_database" in joined_args:
            assert env["PGOPTIONS"] == "-c default_transaction_read_only=on"
            assert "LEDGERLENS_TRACE_KEY" not in env
            jobs.append("check")
        else:
            assert command[1:] == ["-m", "ledgerlens.observability.public_trace", "--check-ingest"]
            assert env["LEDGERLENS_TRACE_KEY"] == TRACE_KEY
            assert env["LEDGERLENS_TRACE_PROJECT"] == "custom-project"
            assert "LEDGERLENS_DATABASE_URL" not in env
            jobs.append("trace")

    def serve(env):
        assert "PGOPTIONS" not in env
        assert env["LEDGERLENS_TRACE_KEY"] == TRACE_KEY
        jobs.append("serve")

    monkeypatch.setattr(provider_demo, "run_job", run)
    monkeypatch.setattr(provider_demo, "serve", serve)
    provider_demo.launch(mode, provider_demo.build_environment(values))

    assert tuple(jobs) == expected


def test_checked_in_migrations_run_in_order_inside_the_provisioning_transaction():
    migrations = provider_demo.read_migrations(Path("supabase/migrations"))

    assert len(migrations) == len(list(Path("supabase/migrations").glob("*.sql")))
    assert len(migrations) > 1
    assert [migration.name for migration in migrations] == sorted(migration.name for migration in migrations)
    assert all("BEGIN;" not in migration.sql.splitlines() for migration in migrations)
    assert all("COMMIT;" not in migration.sql.splitlines() for migration in migrations)
    assert any("CREATE TABLE IF NOT EXISTS sandbox_branches" in migration.sql for migration in migrations)
    assert any("DO $groups$" in migration.sql and "BEGIN" in migration.sql.splitlines() for migration in migrations)


@pytest.mark.parametrize("port", ("0", "65536", "-1", "not-a-port", "05000", "8011"))
def test_rejects_invalid_or_conflicting_loopback_ports(port):
    with pytest.raises(provider_demo.DemoError, match="LEDGERLENS_DEMO_PORT"):
        provider_demo.build_environment({**configuration(), "LEDGERLENS_DEMO_PORT": port})


def test_custom_ports_reach_the_child_and_the_api_base_url():
    env = provider_demo.build_environment(
        {**configuration(), "LEDGERLENS_DEMO_PORT": "8501", "LEDGERLENS_DEMO_API_PORT": "8000"}
    )

    assert env["LEDGERLENS_DEMO_PORT"] == "8501"
    assert env["LEDGERLENS_DEMO_API_PORT"] == "8000"
    assert env["LEDGERLENS_API_BASE_URL"] == "http://127.0.0.1:8000"


def test_database_check_opens_a_read_only_transaction_and_validates_a_recording(monkeypatch):
    import hashlib
    from unittest.mock import MagicMock

    import psycopg

    from ledgerlens import classic_store
    from ledgerlens.replay import postgres

    dsn = configuration()["LEDGERLENS_DATABASE_URL"]
    monkeypatch.setenv("LEDGERLENS_DATABASE_URL", dsn)
    monkeypatch.setenv("LEDGERLENS_SUPABASE_PROJECT_REF", PROJECT)
    monkeypatch.setenv("LEDGERLENS_LEDGER_DB", "synthetic.ref.json")
    conn = MagicMock(spec=psycopg.Connection)
    directory = Path("supabase/migrations")
    digests = [
        (path.name, hashlib.sha256(path.read_bytes()).hexdigest())
        for path in sorted(directory.glob("*.sql"))
    ]
    import json

    digest = hashlib.sha256(json.dumps(digests).encode()).hexdigest()
    conn.execute.return_value.fetchone.return_value = (digest, True)
    loaded = []

    def connect(conninfo, **kwargs):
        psycopg.conninfo.make_conninfo(conninfo, **kwargs)
        assert conninfo == dsn
        conn.__enter__.return_value = conn
        return conn

    def load_ledger(reference):
        loaded.append(reference)

    def load_replay(recording):
        loaded.append(recording)
        assert recording.dsn == dsn

    monkeypatch.setattr(psycopg, "connect", connect)
    monkeypatch.setattr(classic_store, "load_document", load_ledger)
    monkeypatch.setattr(postgres, "validated_recording", load_replay)

    provider_demo.check_database()

    assert conn.read_only is True
    assert loaded[0] == "synthetic.ref.json"
    expected = hashlib.sha256(Path("data/eval/replay/s01/manifest.json").read_bytes()).hexdigest()
    assert loaded[1].digest == expected
    queries = " ".join(str(call.args[0]) for call in conn.execute.call_args_list)
    for table in ("sandbox_branches", "sandbox_events", "sandbox_commands"):
        assert table in queries


@pytest.mark.parametrize("existing", ["auth.users", "storage.buckets", "storage.objects"])
def test_hosted_content_blocks_migrations_before_writes(existing):
    from unittest.mock import MagicMock

    conn = MagicMock()
    statements = []

    def execute(statement, *args):
        statements.append(statement)
        result = MagicMock()
        result.fetchone.return_value = ("to_regnamespace" in statement or existing in statement,)
        return result

    conn.execute.side_effect = execute
    with pytest.raises(provider_demo.DemoError, match="dedicated"):
        provider_demo._migrate(conn, PROJECT)
    assert not any("CREATE TABLE" in statement for statement in statements)


def test_termination_unwinds_the_server_cleanup():
    import signal

    with pytest.raises(SystemExit) as stopped:
        provider_demo.stop_on_signal(signal.SIGTERM, None)
    assert stopped.value.code == 143


@pytest.mark.parametrize(("override", "expected"), [(None, "0"), ("1", "1")])
def test_only_web_services_offer_optional_investigations(monkeypatch, override, expected):
    values = configuration()
    if override is not None:
        values["LEDGERLENS_OFFLINE"] = override
    jobs = []
    monkeypatch.setattr(provider_demo, "run_job", lambda command, env, **kwargs: jobs.append(env))
    monkeypatch.setattr(provider_demo, "serve", jobs.append)
    provider_demo.launch(provider_demo.SERVE, provider_demo.build_environment(values))
    check, web = jobs
    assert check["LEDGERLENS_OFFLINE"] == "1"
    assert web["LEDGERLENS_OFFLINE"] == expected
    assert "OPENAI_API_KEY" not in web
