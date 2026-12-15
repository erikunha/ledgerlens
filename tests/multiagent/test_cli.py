"""Exercise the documented CLI across new processes, including review receipts and offline isolation."""

import json
import os
import subprocess
import sys
from dataclasses import replace
from textwrap import dedent

import pytest

from ledgerlens.multiagent.runtime_db import connect_runtime
from ledgerlens.multiagent.state import Notice


def cli(store, *args):
    proc = subprocess.run(
        [sys.executable, "-m", "ledgerlens.multiagent.cli", *args],
        env={**os.environ, "LEDGERLENS_DATABASE_URL": store, "LEDGERLENS_OFFLINE": "1", "LANGSMITH_TRACING": "false"},
        text=True,
        capture_output=True,
        timeout=40,
    )
    assert proc.returncode == 0, (proc.stderr, proc.stdout)
    return [json.loads(line) for line in proc.stdout.splitlines()]


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ('from ledgerlens.multiagent.cli import main; main(["--help"])', "{start,inspect,events,review}"),
        (
            """
            from ledgerlens.multiagent.ledger_backend import profile_ledger_reader
            from ledgerlens.multiagent.policy_backend import profile_policy_search
            from ledgerlens.multiagent.profile import load_profile
            from ledgerlens.multiagent.workbench import open_workbench

            profile = load_profile()
            with open_workbench(
                profile, case_id="EC-01", ledger_reader=profile_ledger_reader,
                policy_search=profile_policy_search(profile),
            ) as bench:
                result = bench.tools["query_ledger"].invoke({"transaction_id": "TX-2048"})
                print(profile.language, bench.account_id, result["data"]["rows"][0]["id"])
            """,
            "pt-BR C-0412 TX-2048",
        ),
    ],
    ids=["help", "profile-workbench"],
)
def test_investigate_without_fastapi(command, expected):
    block_fastapi = 'import sys; sys.modules["fastapi"] = None\n'
    proc = subprocess.run(
        [sys.executable, "-c", block_fastapi + dedent(command)],
        env={**os.environ, "LEDGERLENS_OFFLINE": "1", "LANGSMITH_TRACING": "false"},
        text=True,
        capture_output=True,
        timeout=40,
    )
    assert proc.returncode == 0, proc.stderr
    assert expected in proc.stdout


def test_resume_survives_process_restart(pg_store):
    store = pg_store
    events = cli(store, "start", "--thread", "review", "--case", "EC-11")
    assert events[-1]["status"] == Notice.WAITING
    assert events[0]["event"] == Notice.START
    (waiting,) = cli(store, "inspect", "--thread", "review", "--format", "json")
    args = (
        "review",
        "--thread",
        "review",
        "--interrupt",
        waiting["interrupt_id"],
        "--revision",
        str(waiting["revision"]),
        "--decision",
        "approve",
        "--format",
        "json",
    )
    (released,) = cli(store, *args)
    assert released["status"] == "encerrado_com_pendencias"
    assert released["result"]["requires_human_review"]
    assert "5,4931" in released["result"]["answer"] and "14,08" not in released["result"]["answer"]
    assert cli(store, *args) == [released]
    assert cli(store, "inspect", "--thread", "review") == [released]


@pytest.mark.parametrize("case_removed", [True, False], ids=["removed", "reassigned"])
def test_reject_checks_current_case_scope_without_opening_sources(pg_store, monkeypatch, capsys, case_removed):
    from ledgerlens.multiagent import cli as entrypoint

    case_id = "EC-11"
    (waiting,) = cli(pg_store, "start", "--thread", "review", "--case", case_id, "--format", "json")
    assert waiting["status"] == Notice.WAITING
    args = (
        "review", "--thread", "review", "--interrupt", waiting["interrupt_id"],
        "--revision", str(waiting["revision"]), "--decision", "reject", "--format", "json",
    )
    profile = entrypoint.load_profile()
    cases = dict(profile.cases)
    case = cases.pop(case_id)
    if not case_removed:
        new_account = min(profile.accounts - {case.account_id})
        cases[case_id] = case.model_copy(update={"account_id": new_account})
    updated_profile = replace(profile, cases=cases)
    monkeypatch.setattr(entrypoint, "load_profile", lambda _: updated_profile)
    monkeypatch.setattr(
        entrypoint,
        "open_workbench",
        lambda *a, **kw: pytest.fail("Rejection unexpectedly opened the evidence sources."),
    )

    assert entrypoint.main(args) == 2
    rejected_request = capsys.readouterr()
    assert not rejected_request.out
    assert json.loads(rejected_request.err) == {"error": "perfil_ou_caso_indisponivel"}
    assert cli(pg_store, "inspect", "--thread", "review", "--format", "json") == [waiting]

    monkeypatch.setattr(entrypoint, "load_profile", lambda _: profile)
    assert entrypoint.main(args) == 0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["run_id"] == waiting["run_id"]
    assert receipt["status"] == "encerrado_com_pendencias" and receipt["result"] is None


def test_free_question_and_plan_execute(pg_store):
    store = pg_store
    out = cli(
        store,
        "start",
        "--thread",
        "free",
        "--question",
        "Why was the refund for TX-2048 smaller?",
        "--strategy",
        "plan-execute",
    )
    assert out[-1]["status"] == "completed" and "17,48" in out[-1]["result"]["answer"]
    public = cli(store, "events", "--thread", "free", "--after", "1")
    assert public[0]["sequence"] == 2 and public[-1]["event"] == Notice.END
    assert len({e["sequence"] for e in public}) == len(public)


def test_checkpoint_retention_estimate(pg_store):
    store = pg_store
    cli(store, "start", "--thread", "example", "--case", "EC-01", "--format", "json")
    with connect_runtime(store) as conn:
        row = conn.execute(
            "SELECT count(*) AS count, sum(pg_column_size(checkpoint)) AS size FROM checkpoints"
        ).fetchone()
        count, size = row["count"], row["size"]
    assert count >= 5 and size > 0
    estimate = (size // count) * count * 365 * 3 * 100
    assert estimate > size
