"""Select a demo profile explicitly so local runs cannot inherit production credentials."""

import argparse
import os
import subprocess
from collections.abc import Sequence
from pathlib import Path

from dotenv import dotenv_values

from scripts import provider_demo as hosted

ROOT = Path(__file__).resolve().parents[1]
DEV, PROD = "dev", "prod"
PORTS = {hosted.PORTAL_PORT_ENV: "--port", hosted.API_PORT_ENV: "--api-port"}
DB_PORT = "LEDGERLENS_DEMO_DB_PORT"
COMMON_KEYS = {*PORTS, hosted.OFFLINE_ENV}
PROFILE_KEYS = {
    DEV: {*COMMON_KEYS, DB_PORT},
    PROD: {*COMMON_KEYS, hosted.PROJECT_REF_ENV, hosted.DATABASE_ENV, *hosted.TRACE_ENV},
}
LOCAL_RUNTIME = (*hosted.SESSION_ENV, "DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG")


def load_profile(profile: str) -> dict[str, str]:
    """Layer shared ports, one profile and explicit process values without interpolation."""
    if profile not in PROFILE_KEYS:
        raise ValueError("Choose dev or prod.")
    keys = PROFILE_KEYS[profile]
    common = dotenv_values(ROOT / ".env", interpolate=False)
    selected = dotenv_values(ROOT / f".env.{profile}", interpolate=False)
    values = {key: value for key, value in common.items() if key in COMMON_KEYS and value}
    values.update({key: value for key, value in selected.items() if key in keys and value})
    runtime = LOCAL_RUNTIME if profile == DEV else hosted.SESSION_ENV
    values.update({key: os.environ[key] for key in (*runtime, *keys) if key in os.environ})
    return values


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile", choices=PROFILE_KEYS)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--prepare", action="store_true", help="Seed a dedicated prod project.")
    modes.add_argument("--check", action="store_true", help="Verify the selected demo and exit.")
    args = parser.parse_args(argv)
    flags = ["--check"] if args.check else []
    if args.profile == PROD:
        return hosted.main(["--prepare"] if args.prepare else flags)
    if args.prepare:
        parser.error("--prepare is only available for prod")
    values = load_profile(DEV)
    command = ["bash", "scripts/start_demo.sh"]
    for key, option in {**PORTS, DB_PORT: "--db-port"}.items():
        if key in values:
            command.extend([option, values[key]])
    return subprocess.run(command + flags, cwd=ROOT, env=values, check=False).returncode


if __name__ == "__main__":
    raise SystemExit(main())
