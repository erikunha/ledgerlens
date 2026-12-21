"""Exercise profile selection with synthetic values so tests never need local secrets."""

from unittest.mock import Mock

import pytest

from scripts import provider_env as profiles


@pytest.fixture
def read_files(monkeypatch):
    def read(path, *, interpolate):
        assert interpolate is False
        return {
            ".env": {"LEDGERLENS_DEMO_PORT": "5201", "LEDGERLENS_TRACE_KEY": "shared"},
            ".env.dev": {"LEDGERLENS_DEMO_PORT": "5202", "LEDGERLENS_DATABASE_URL": "wrong"},
            ".env.prod": {"LEDGERLENS_DATABASE_URL": "hosted", "LANGSMITH_TRACING": "true"},
        }[path.name]

    stub = Mock(side_effect=read)
    monkeypatch.setattr(profiles, "dotenv_values", stub)
    monkeypatch.setattr(profiles.os, "environ", {"PATH": "/bin", "LEDGERLENS_DATABASE_URL": "process"})
    return stub


def test_local_never_loads_production_or_inherits_secrets(read_files):
    values = profiles.load_profile("dev")
    assert [call.args[0].name for call in read_files.call_args_list] == [".env", ".env.dev"]
    assert values["LEDGERLENS_DEMO_PORT"] == "5202"
    assert not {"LEDGERLENS_DATABASE_URL", "LEDGERLENS_TRACE_KEY"} & values.keys()


def test_only_explicit_production_accepts_provider_settings(read_files):
    values = profiles.load_profile("prod")
    assert values["LEDGERLENS_DATABASE_URL"] == "process"
    assert values["LEDGERLENS_DEMO_PORT"] == "5201"
    assert not {"LEDGERLENS_TRACE_KEY", "LANGSMITH_TRACING"} & values.keys()
    profiles.os.environ.clear()
    assert profiles.load_profile("prod")["LEDGERLENS_DATABASE_URL"] == "hosted"


def test_profiles_are_explicit_and_bounded(read_files):
    with pytest.raises(ValueError):
        profiles.load_profile("../prod")
    read_files.assert_not_called()


def test_local_check_uses_script_without_secrets(read_files, monkeypatch):
    launch = Mock(return_value=Mock(returncode=0))
    monkeypatch.setattr(profiles.subprocess, "run", launch)
    assert profiles.main(["dev", "--check"]) == 0
    assert launch.call_args.args[0] == ["bash", "scripts/start_demo.sh", "--port", "5202", "--check"]
    assert "LEDGERLENS_DATABASE_URL" not in launch.call_args.kwargs["env"]
    with pytest.raises(SystemExit):
        profiles.main(["dev", "--prepare"])


@pytest.mark.parametrize("profile", ["dev", "prod"])
def test_profiles_respect_explicit_offline_mode_without_inheriting_operator_key(read_files, profile):
    profiles.os.environ.update(LEDGERLENS_OFFLINE="1", OPENAI_API_KEY="test-operator")
    values = profiles.load_profile(profile)
    assert values["LEDGERLENS_OFFLINE"] == "1"
    assert "OPENAI_API_KEY" not in values
