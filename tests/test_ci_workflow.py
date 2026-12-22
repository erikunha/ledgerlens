"""Check dependency and database preparation for the CI gates.

Why: the gate calls ruff and pytest, which come from the dev extra. A `uv sync` without the extras
removes those tools and the gate fails with "Failed to spawn: ruff".
"""

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def _extras(text: str) -> set[str]:
    return set(re.findall(r"--extra (\w+)", text))


def test_ci_sync_installs_readme_extras():
    workflow = (ROOT / ".github/workflows/gate.yml").read_text(encoding="utf-8")
    sync = [line for line in workflow.splitlines() if "uv sync" in line]
    assert sync, "gate.yml has no uv sync step"
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    readme_sync = next(line for line in readme.splitlines() if "uv sync" in line)
    assert "dev" in _extras(sync[0])
    assert _extras(readme_sync) <= _extras(sync[0])


def test_web_gate_provisions_postgres_before_testing():
    workflow = yaml.safe_load((ROOT / ".github/workflows/gate.yml").read_text(encoding="utf-8"))
    web = workflow["jobs"]["web"]
    postgres = web.get("services", {}).get("postgres")
    assert postgres, "The web gate needs its own PostgreSQL service"
    assert "5433:5432" in postgres["ports"]

    env = web["env"]
    assert env["LEDGERLENS_OFFLINE"] == "1"
    local_dsn = "postgresql://ledgerlens@127.0.0.1:5433"
    assert env["LEDGERLENS_SANDBOX_DATABASE_URL"] == f"{local_dsn}/ledgerlens_sandbox"
    assert env["LEDGERLENS_TEST_SANDBOX_DATABASE_URL"] == f"{local_dsn}/ledgerlens_sandbox"
    for key in ("LEDGERLENS_DATABASE_URL", "LEDGERLENS_TEST_DATABASE_URL", "LEDGERLENS_RECORDINGS_TEST_DSN"):
        assert env[key] == f"{local_dsn}/ledgerlens_multiagent"

    commands = "\n".join(step.get("run", "") for step in web["steps"])
    required_order = (
        "scripts/apply_sandbox_schema.py",
        "supabase/migrations/*.sql",
        "ledgerlens.multiagent.runtime_db",
        "build_sample_ledger(",
        "scripts.seed_recording_snapshots",
        "scripts.replay_store sync",
        "bash scripts/gate_web.sh",
    )
    for command in required_order:
        assert command in commands, f"The web gate is missing {command}"
    positions = [commands.index(command) for command in required_order]
    assert positions == sorted(positions), "Prepare the databases and catalogs before running the web gate"


def test_compose_defaults_to_the_same_database_for_the_api_and_simulator():
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    services = compose["services"]
    api = services["api"]
    assert "postgres" not in api.get("depends_on", {})
    assert services["postgres"]["profiles"] == ["legacy-sandbox"]
    assert api["environment"]["LEDGERLENS_DATABASE_URL"] == services["demo"]["environment"]["LEDGERLENS_DATABASE_URL"]
    assert api["environment"]["LEDGERLENS_SANDBOX_DATABASE_URL"] == "${LEDGERLENS_SANDBOX_DATABASE_URL:-}"
