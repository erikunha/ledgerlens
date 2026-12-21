"""Run the public demo against a dedicated Supabase project on the developer's account."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit
from urllib.request import HTTPError, ProxyHandler, URLError, build_opener

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo

ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS = ROOT / "supabase" / "migrations"
PROJECT_REF_ENV = "LEDGERLENS_SUPABASE_PROJECT_REF"
DATABASE_ENV = "LEDGERLENS_DATABASE_URL"
TRACE_KEY_ENV = "LEDGERLENS_TRACE_KEY"
TRACE_PROJECT_ENV = "LEDGERLENS_TRACE_PROJECT"
LEDGER_REF_ENV = "LEDGERLENS_LEDGER_DB"
DIRECT_HOST = "db.{ref}.supabase.co"
POOLER_HOST = re.compile(r"[a-z0-9-]+\.pooler\.supabase\.com")
PROJECT_REF = re.compile(r"[a-z0-9]{20}")
POSTGRES = "postgres"
POSTGRES_PORT = "5432"
VERIFY_FULL = "verify-full"
SSL_MODE = "sslmode"
SSL_ROOT_CERT = "sslrootcert"
SYSTEM_CA = "system"
CONNECT_TIMEOUT = 10
LOCAL_HOST = "127.0.0.1"
OFFLINE_ENV = "LEDGERLENS_OFFLINE"
PORTAL_PORT_ENV = "LEDGERLENS_DEMO_PORT"
API_PORT_ENV = "LEDGERLENS_DEMO_API_PORT"
PORTAL_PORT = "55524"
API_PORT = "8011"
MAX_PORT = 65535
PORT = re.compile(r"[1-9][0-9]{0,4}")
STARTUP_TIMEOUT = 90
STOP_TIMEOUT = 5
POLL_INTERVAL = 0.25
PREPARE = "prepare"
CHECK = "check"
SERVE = "serve"
DATABASE_LOCK = "ledgerlens_local_demo:provision"
DEMO_SCHEMA = "ledgerlens_local_demo"
SUPABASE_SCHEMAS = [
    "auth", "extensions", "graphql", "graphql_public", "information_schema", "net", "public", "realtime",
    "storage", "supabase_functions", "supabase_migrations", "vault", "_analytics", "_realtime",
]
SESSION_ENV = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR")
TRACE_ENV = (TRACE_KEY_ENV, TRACE_PROJECT_ENV)
TRACE_DISABLED = {
    "LANGSMITH_TRACING": "false",
    "LANGSMITH_TRACING_V2": "false",
    "LANGCHAIN_TRACING_V2": "false",
}
POSTGRES_URI_SCHEMES = {"postgresql", POSTGRES}
BEGIN = "BEGIN;"
COMMIT = "COMMIT;"
COMMENT = "--"
POOLER_USER_SEPARATOR = "."
HOSTED_CONTENT = (
    "SELECT EXISTS (SELECT FROM auth.users)",
    "SELECT EXISTS (SELECT FROM storage.buckets)",
    "SELECT EXISTS (SELECT FROM storage.objects)",
)
INGEST_CHECK = "--check-ingest"
CURRENT_DEMO = "SELECT migration_digest, ready FROM ledgerlens_local_demo.preparation WHERE project_ref = %s"


class DemoError(RuntimeError):
    """Describe a failed launch without including provider values."""


def _validated_dsn(raw: str, project: str) -> str:
    try:
        url = urlsplit(raw)
        pairs = parse_qsl(url.query, keep_blank_values=True, strict_parsing=True)
        options = dict(pairs)
        parameters = conninfo_to_dict(raw)
    except (ValueError, psycopg.Error):
        raise DemoError("Use a Supabase PostgreSQL connection URI.") from None
    if (
        url.scheme not in POSTGRES_URI_SCHEMES
        or url.fragment
        or len(options) != len(pairs)
        or options.keys() - {SSL_MODE, SSL_ROOT_CERT}
    ):
        raise DemoError("Use the dashboard connection URI with only sslmode and sslrootcert options.")

    host = parameters.get("host", "")
    user = parameters.get("user")
    direct = host == DIRECT_HOST.format(ref=project) and user == POSTGRES
    pooled = POOLER_HOST.fullmatch(host) and user == f"{POSTGRES}{POOLER_USER_SEPARATOR}{project}"
    if not (
        (direct or pooled)
        and parameters.get("port") == POSTGRES_PORT
        and parameters.get("dbname") == POSTGRES
        and parameters.get("password")
    ):
        raise DemoError("Use the matching Supabase direct or session pooler URI on port 5432 with its password.")

    root_cert = options.get(SSL_ROOT_CERT, "")
    if options.get(SSL_MODE) != VERIFY_FULL or not (root_cert == SYSTEM_CA or Path(root_cert).is_absolute()):
        raise DemoError("Set sslmode=verify-full and sslrootcert to an absolute CA path or system.")
    return make_conninfo(
        host=host,
        user=user,
        password=parameters["password"],
        port=POSTGRES_PORT,
        dbname=POSTGRES,
        sslmode=VERIFY_FULL,
        sslrootcert=root_cert,
        sslcertmode="disable",
        gssencmode="disable",
        connect_timeout=CONNECT_TIMEOUT,
    )


def _port(values: Mapping[str, str], key: str, default: str) -> str:
    port = values.get(key, default)
    if not PORT.fullmatch(port) or int(port) > MAX_PORT:
        raise DemoError(f"Set {key} to a port from 1 to {MAX_PORT}.")
    return port


def build_environment(values: Mapping[str, str]) -> dict[str, str]:
    """Validate the destination before creating an allowlisted child environment."""
    project = values.get(PROJECT_REF_ENV, "").strip()
    if not PROJECT_REF.fullmatch(project):
        raise DemoError(f"Set {PROJECT_REF_ENV} to the project reference from the Supabase dashboard.")
    dsn = _validated_dsn(values.get(DATABASE_ENV, "").strip(), project)

    trace_key = values.get(TRACE_KEY_ENV, "").strip()
    trace_project = values.get(TRACE_PROJECT_ENV, "").strip()
    if bool(trace_key) != bool(trace_project):
        raise DemoError(f"Set both {TRACE_KEY_ENV} and {TRACE_PROJECT_ENV} for optional tracing.")

    portal_port = _port(values, PORTAL_PORT_ENV, PORTAL_PORT)
    api_port = _port(values, API_PORT_ENV, API_PORT)
    if portal_port == api_port:
        raise DemoError(f"Set {PORTAL_PORT_ENV} and {API_PORT_ENV} to different ports.")
    runtime = ROOT / "data" / "runtime" / f"provider-demo-{project}"
    env = {
        **{key: os.environ[key] for key in SESSION_ENV if key in os.environ},
        **TRACE_DISABLED,
        "LEDGERLENS_ENV_FILE": os.devnull,
        OFFLINE_ENV: values.get(OFFLINE_ENV, "0"),
        "HF_HUB_OFFLINE": "1",
        "TRANSFORMERS_OFFLINE": "1",
        "STREAMLIT_BROWSER_GATHER_USAGE_STATS": "false",
        "STREAMLIT_SERVER_HEADLESS": "true",
        "STREAMLIT_SERVER_ADDRESS": LOCAL_HOST,
        "STREAMLIT_SERVER_BASE_URL_PATH": "",
        DATABASE_ENV: dsn,
        "SUPABASE_DB_URL": dsn,
        PROJECT_REF_ENV: project,
        "LEDGERLENS_RUNTIME_DIR": str(runtime / "app"),
        LEDGER_REF_ENV: str(runtime / "ledger.ref.json"),
        PORTAL_PORT_ENV: portal_port,
        API_PORT_ENV: api_port,
        "LEDGERLENS_API_BASE_URL": f"http://{LOCAL_HOST}:{api_port}",
    }
    if trace_key:
        env.update({TRACE_KEY_ENV: trace_key, TRACE_PROJECT_ENV: trace_project})
    return env


@dataclass(frozen=True)
class Migration:
    name: str
    digest: str
    sql: str


def read_migrations(directory: Path) -> list[Migration]:
    """Remove each SQL file's outer transaction so every migration commits together."""
    migrations = []
    for path in sorted(directory.glob("*.sql")):
        payload = path.read_bytes()
        lines = payload.decode("utf-8").strip().splitlines()
        first = next((i for i, line in enumerate(lines) if line.strip() and not line.startswith(COMMENT)), None)
        if first is None:
            raise DemoError("A Supabase migration is empty.")
        if lines[first] == BEGIN and lines[-1] == COMMIT:
            lines = lines[first + 1 : -1]
        if any(line in {BEGIN, COMMIT} for line in lines):
            raise DemoError("A Supabase migration has an unexpected transaction boundary.")
        migrations.append(Migration(path.name, hashlib.sha256(payload).hexdigest(), "\n".join(lines)))
    if not migrations:
        raise DemoError("No Supabase migrations were found.")
    return migrations


def _migration_digest(migrations: list[Migration]) -> str:
    manifest = [(migration.name, migration.digest) for migration in migrations]
    return hashlib.sha256(json.dumps(manifest).encode()).hexdigest()


def _migrate(conn: psycopg.Connection, project: str) -> None:
    migrations = read_migrations(MIGRATIONS)
    digest = _migration_digest(migrations)
    with conn.transaction():
        conn.execute("SET LOCAL search_path TO pg_catalog")
        marker, = conn.execute(
            "SELECT to_regclass('ledgerlens_local_demo.preparation') IS NOT NULL"
        ).fetchone()
        if marker:
            prepared = conn.execute(CURRENT_DEMO, (project,)).fetchone()
            if prepared is None or prepared[0] != digest:
                raise DemoError("Use a new dedicated Supabase project for this migration set.")
            return
        used, = conn.execute(
            """
            SELECT EXISTS (
                SELECT FROM pg_namespace WHERE left(nspname, 3) <> 'pg_' AND nspname <> ALL(%s)
            ) OR EXISTS (
                SELECT FROM pg_class WHERE relnamespace = 'public'::regnamespace
            ) OR EXISTS (
                SELECT FROM pg_proc WHERE pronamespace = 'public'::regnamespace
            ) OR EXISTS (
                SELECT FROM pg_roles WHERE left(rolname, 11) = 'ledgerlens_'
            )
            """,
            (SUPABASE_SCHEMAS,),
        ).fetchone()
        # A dedicated project can have service schemas before any user data exists.
        has_services, = conn.execute(
            "SELECT to_regnamespace('auth') IS NOT NULL OR to_regnamespace('storage') IS NOT NULL"
        ).fetchone()
        if used or (has_services and any(conn.execute(query).fetchone()[0] for query in HOSTED_CONTENT)):
            raise DemoError("Prepare requires a new dedicated Supabase project.")

        for migration in migrations:
            # The standalone sandbox migration creates its tables in public.
            conn.execute("SET LOCAL search_path TO public, extensions")
            conn.execute(migration.sql)
        conn.execute(f"CREATE SCHEMA {DEMO_SCHEMA}")
        conn.execute("REVOKE ALL ON SCHEMA ledgerlens_local_demo FROM PUBLIC")
        conn.execute(
            "CREATE TABLE ledgerlens_local_demo.preparation "
            "(project_ref text PRIMARY KEY, migration_digest text NOT NULL, ready boolean NOT NULL DEFAULT false)"
        )
        conn.execute(
            "INSERT INTO ledgerlens_local_demo.preparation (project_ref, migration_digest) VALUES (%s,%s)",
            (project, digest),
        )


def prepare_database() -> None:
    """Apply the schema and seed the demo while holding one PostgreSQL session lock."""
    from ledgerlens.eval.dataset import build_sample_ledger
    from ledgerlens.multiagent.runtime_db import setup_checkpoints
    from scripts.replay_store import SYNC
    from scripts.replay_store import main as replay
    from scripts.seed_recording_snapshots import seed

    dsn = os.environ[DATABASE_ENV]
    project = os.environ[PROJECT_REF_ENV]
    with psycopg.connect(dsn, autocommit=True) as conn:
        # Keep this session open while the seed helpers commit through their own connections.
        conn.execute("SELECT pg_advisory_lock(hashtextextended(%s, 0))", (DATABASE_LOCK,))
        _migrate(conn, project)
        setup_checkpoints(dsn)
        build_sample_ledger(os.environ[LEDGER_REF_ENV])
        seed()
        if replay([SYNC]):
            raise DemoError("The published recordings could not be imported.")
        conn.execute("UPDATE ledgerlens_local_demo.preparation SET ready = true WHERE project_ref = %s", (project,))


def check_database() -> None:
    """Verify connectivity, one seeded ledger generation and a complete stored replay."""
    from ledgerlens.classic_store import load_document
    from ledgerlens.replay.bundle import MANIFEST_FILE
    from ledgerlens.replay.postgres import StoredRecording, validated_recording

    dsn = os.environ[DATABASE_ENV]
    project = os.environ[PROJECT_REF_ENV]
    digest = _migration_digest(read_migrations(MIGRATIONS))
    with psycopg.connect(dsn) as conn:
        conn.read_only = True
        if conn.execute(CURRENT_DEMO, (project,)).fetchone() != (digest, True):
            raise DemoError("Run --prepare for this dedicated Supabase project first.")
        conn.execute("SELECT 1 FROM ledgerlens_runtime.checkpoints LIMIT 1")
        conn.execute("SELECT branch_id, generation FROM public.sandbox_branches LIMIT 0")
        conn.execute("SELECT branch_id, event_uid FROM public.sandbox_events LIMIT 0")
        conn.execute("SELECT branch_id, response_verdict FROM public.sandbox_commands LIMIT 0")
    load_document(os.environ[LEDGER_REF_ENV])
    manifest = ROOT / "data" / "eval" / "replay" / "s01" / MANIFEST_FILE
    validated_recording(StoredRecording(hashlib.sha256(manifest.read_bytes()).hexdigest(), dsn))


def run_job(command: list[str], env: dict[str, str], *, label: str) -> None:
    # Child failures may include a provider response. Use only the local operation label.
    result = subprocess.run(
        command, cwd=ROOT, env=env,
        stdout=None if command[-1] == INGEST_CHECK else subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, check=False,
    )
    if result.returncode:
        raise DemoError(label)


def _reachable(url: str) -> bool:
    opener = build_opener(ProxyHandler({}))
    try:
        with opener.open(url, timeout=1) as response:
            return response.status == 200
    except (HTTPError, URLError, TimeoutError):
        return False


def stop_on_signal(signum, frame) -> None:
    """Unwind the child cleanup on termination just as on Ctrl+C."""
    raise SystemExit(128 + signum)


def serve(env: dict[str, str]) -> None:
    """Start the public Streamlit portal and simulator API on loopback."""
    portal_port = env[PORTAL_PORT_ENV]
    api_port = env[API_PORT_ENV]
    portal_url = f"http://{LOCAL_HOST}:{portal_port}"
    api_url = env["LEDGERLENS_API_BASE_URL"]
    commands = (
        [
            sys.executable, "-c", "from ledgerlens.api.wiring import main; main()",
            "--host", LOCAL_HOST, "--port", api_port,
        ],
        [sys.executable, "-m", "uvicorn", "app.server:portal", "--host", LOCAL_HOST, "--port", portal_port],
    )
    health_urls = (f"{api_url}/openapi.json", f"{portal_url}/_stcore/health")
    if any(_reachable(url) for url in health_urls):
        raise DemoError("Stop the existing portal or API before starting the provider demo.")

    processes = []
    try:
        for command in commands:
            child_env = env if command is commands[-1] else {k: v for k, v in env.items() if k not in TRACE_ENV}
            processes.append(subprocess.Popen(
                command, cwd=ROOT, env=child_env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            ))
        deadline = time.monotonic() + STARTUP_TIMEOUT
        while time.monotonic() < deadline and all(process.poll() is None for process in processes):
            if all(_reachable(url) for url in health_urls):
                print(f"LedgerLens portal {portal_url}\nSimulator API {api_url}\nPress Ctrl+C to stop.", flush=True)
                while all(process.poll() is None for process in processes):
                    time.sleep(POLL_INTERVAL)
                raise DemoError("A demo server stopped.")
            time.sleep(POLL_INTERVAL)
        raise DemoError(f"The portal or API failed to start. Check ports {portal_port} and {api_port}.")
    finally:
        for process in processes:
            if process.poll() is None:
                process.terminate()
        for process in processes:
            try:
                process.wait(timeout=STOP_TIMEOUT)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def launch(mode: str, env: dict[str, str]) -> None:
    """Dispatch provisioning, verification or serving with only their required secrets."""
    db_env = {key: value for key, value in env.items() if key not in TRACE_ENV}
    db_env[OFFLINE_ENV] = "1"
    if mode == PREPARE:
        run_job(
            [sys.executable, "-c", "from scripts.provider_demo import prepare_database; prepare_database()"],
            db_env,
            label="Preparation failed. Check TLS, database permissions and the dedicated project.",
        )
    run_job(
        [sys.executable, "-c", "from scripts.provider_demo import check_database; check_database()"],
        {**db_env, "PGOPTIONS": "-c default_transaction_read_only=on"},
        label="Database verification failed. Check TLS and run --prepare on the dedicated project.",
    )
    if mode == CHECK and TRACE_KEY_ENV in env:
        trace_env = {key: env[key] for key in (*SESSION_ENV, *TRACE_ENV, *TRACE_DISABLED) if key in env}
        trace_env["LEDGERLENS_ENV_FILE"] = os.devnull
        run_job(
            [sys.executable, "-m", "ledgerlens.observability.public_trace", INGEST_CHECK],
            trace_env,
            label="LangSmith verification failed. Check the configured project and trace key.",
        )
    if mode == SERVE:
        previous = signal.signal(signal.SIGTERM, stop_on_signal)
        try:
            serve(env)
        finally:
            signal.signal(signal.SIGTERM, previous)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--prepare", dest="mode", action="store_const", const=PREPARE,
                       help="Apply migrations and import synthetic data into a new dedicated project.")
    modes.add_argument("--check", dest="mode", action="store_const", const=CHECK,
                       help="Verify the prepared database and optional LangSmith project without starting servers.")
    parser.set_defaults(mode=SERVE)
    args = parser.parse_args(argv)

    try:
        from scripts.provider_env import load_profile

        launch(args.mode, build_environment(load_profile("prod")))
    except (DemoError, OSError, ValueError) as error:
        reason = str(error) if isinstance(error, DemoError) else "Provider configuration or startup failed."
        print(f"provider_demo: {reason}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    if args.mode != SERVE:
        print("Supabase sample and replay verified.")
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
