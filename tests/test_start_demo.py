"""Check that demo usage errors have no startup side effects."""

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "start_demo.sh"


def invoke(*arguments: str) -> subprocess.CompletedProcess[str]:
    """Run without the demo prerequisites on PATH."""
    return subprocess.run(
        ["/bin/bash", str(SCRIPT), *arguments],
        env={**os.environ, "PATH": "/nonexistent"},
        text=True,
        capture_output=True,
        check=False,
        timeout=10,
    )


def test_help_and_prerequisite_retry():
    help_result = invoke("--help")
    assert help_result.returncode == 0
    assert "--db-port" in help_result.stdout

    for _ in range(2):
        missing = invoke("--check")
        assert missing.returncode != 0
        assert "Missing prerequisite" in missing.stderr


@pytest.mark.parametrize(
    "options",
    [
        ("--port", "0"),
        ("--api-port", "65536"),
        ("--db-port", "01234"),
        ("--port", "5+5"),
        ("--port", "8011"),
        ("--port",),
        ("--unexpected",),
        ("--check", "investigate", "--help"),
    ],
)
def test_invalid_arguments_fail_before_prerequisites(options):
    result = invoke(*options)
    assert result.returncode != 0
    assert "Usage:" in result.stderr
    assert "Missing prerequisite" not in result.stderr


def test_foreign_volume_is_refused_before_database_changes(tmp_path):
    """Keep a same-name volume that has a different owner label."""
    calls = tmp_path / "calls"
    fake_docker = tmp_path / "docker"
    fake_docker.write_text(
        r"""#!/bin/bash
printf '%s\n' "$*" >> "$DEMO_TEST_CALLS"
case "$1 $2" in
    "context inspect") printf '%s\n' unix:///test-docker.sock ;;
    "info --format") printf '%s\n' 29.0.0 ;;
    "volume inspect")
        if [[ "$3" == --format ]]; then printf '%s\n' other-project; fi
        ;;
    *) exit 90 ;;
esac
""",
        encoding="utf-8",
    )
    fake_docker.chmod(0o755)
    fake_supabase = tmp_path / "supabase"
    fake_supabase.write_text(
        '#!/bin/bash\nprintf "%s\\n" "supabase $*" >> "$DEMO_TEST_CALLS"\nexit 91\n',
        encoding="utf-8",
    )
    fake_supabase.chmod(0o755)

    result = subprocess.run(
        [
            "/bin/bash",
            str(ROOT / "scripts" / "start_demo_db.sh"),
            str(ROOT / "supabase" / "migrations"),
            str(tmp_path / "runtime"),
            "55622",
            "test-project",
        ],
        env={"PATH": str(tmp_path), "DEMO_TEST_CALLS": str(calls)},
        text=True,
        capture_output=True,
        check=False,
        timeout=10,
    )

    assert result.returncode == 1
    assert "Existing volume test-project-postgres does not belong to this demo." in result.stderr
    assert [line.split()[:2] for line in calls.read_text(encoding="utf-8").splitlines()] == [
        ["context", "inspect"],
        ["info", "--format"],
        ["volume", "inspect"],
        ["volume", "inspect"],
    ]


@pytest.mark.parametrize(("override", "expected"), [(None, "0"), ("1", "1")])
def test_only_web_processes_allow_optional_investigations(tmp_path, override, expected):
    """Observe the real launcher's child environments without a database or network."""
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    launcher = scripts / SCRIPT.name
    launcher.write_bytes(SCRIPT.read_bytes())
    (scripts / "start_demo_db.sh").write_text("exit 0\n")
    binaries = tmp_path / ".venv" / "bin"
    binaries.mkdir(parents=True)
    for name in ("docker", "supabase", "uv", "curl", "python", "ledgerlens-demo", "streamlit"):
        program = binaries / name
        program.write_text(
            """#!/bin/bash
case "${0##*/}" in
    python) [[ "$1" == "-" ]] && exit 0 ;;
    ledgerlens-demo|streamlit) ;;
    curl) sleep 0.1; exit 0 ;;
    *) exit 0 ;;
esac
echo "${0##*/} $LEDGERLENS_OFFLINE ${LEDGERLENS_LOCAL_REVIEW:-0} ${OPENAI_API_KEY:-none}" >> calls
if [[ "${0##*/}" != python ]]; then exec sleep 10; fi
"""
        )
        program.chmod(0o755)
    env = {"PATH": f"{binaries}:/usr/bin:/bin", "HOME": str(tmp_path), "OPENAI_API_KEY": "operator"}
    if override is not None:
        env["LEDGERLENS_OFFLINE"] = override
    subprocess.run(["/bin/bash", str(launcher), "--check"], env=env, check=True, timeout=12)
    calls = (tmp_path / "calls").read_text().splitlines()
    assert calls[:-2] and set(calls[:-2]) == {"python 1 0 none"}
    assert set(calls[-2:]) == {f"ledgerlens-demo {expected} 0 none", f"streamlit {expected} 1 none"}
