"""Challenge the three evaluation levels against errors each must detect."""

import json
import os
import subprocess
import sys
from copy import deepcopy
from decimal import Decimal
from pathlib import Path
from time import monotonic, sleep
from types import SimpleNamespace

import pytest
from langsmith import Client, RunTree, tracing_context

from ledgerlens import config
from ledgerlens.multiagent import evaluation
from ledgerlens.multiagent.facts import answer_for
from ledgerlens.multiagent.investigator import Strategy, investigate_case
from ledgerlens.multiagent.locale_data import text
from ledgerlens.multiagent.profile import load_profile
from ledgerlens.multiagent.state import COMPLETED, READER, REVIEWER, WITH_PENDING, Notice, Origin, Reason
from ledgerlens.multiagent.workbench import open_workbench
from ledgerlens.schemas import InvestigationResult

_REFERENCE = "fx:EUR:BRL:2026-10-20"
_OUTAGE = "fx:unavailable:EUR:BRL:2026-10-20"


def test_hosted_comparison_requires_its_configured_destination(monkeypatch, tmp_path):
    monkeypatch.setenv("LEDGERLENS_ENV_FILE", str(tmp_path / "absent.env"))
    for name in (config.LANGSMITH_API_KEY_ENV, config.LANGSMITH_PROJECT_ENV, config.LANGSMITH_WORKSPACE_ENV):
        monkeypatch.delenv(name, raising=False)
    clients = []
    monkeypatch.setattr(evaluation, "Client", lambda **options: clients.append(options))
    with pytest.raises(ValueError):
        evaluation._comparison_client("team-a-cases", "team-a-experiment", registered=False)
    monkeypatch.setenv(config.LANGSMITH_API_KEY_ENV, "synthetic-test-key")
    monkeypatch.setenv(config.LANGSMITH_PROJECT_ENV, "team-a")
    monkeypatch.setenv(config.LANGSMITH_WORKSPACE_ENV, "configured-workspace")
    for dataset, project in (("team-b-cases", "team-a-experiment"), ("team-a-cases", "team-ab-experiment")):
        with pytest.raises(ValueError):
            evaluation._comparison_client(dataset, project, registered=False)
    assert not clients
    evaluation._comparison_client("team-a-cases", "team-a-experiment", registered=False)
    assert clients == [{"api_key": "synthetic-test-key", "workspace_id": "configured-workspace"}]


def test_answer_rejects_correct_amount_with_wrong_currency_and_orphan_citation():
    from ledgerlens.multiagent.evaluation import evaluate_answer, load_manifest

    profile = load_profile()
    case = load_manifest(profile).cases[0]
    with open_workbench(profile, case_id=case.case_id) as workbench:
        result = investigate_case(workbench)
        assert evaluate_answer(case, result, workbench.resolve).passed == 1
        wrong_currency = result.model_copy(deep=True)
        for claim in wrong_currency.claims:
            if claim.numeric is not None:
                claim.numeric.unit = "USD"
        score = evaluate_answer(case, wrong_currency, workbench.resolve)
        assert score.failed == 1
        assert "required_amount" in score.issues

        orphan = result.model_copy(deep=True)
        orphan.claims[0].evidence_ids.append("api:transaction:TX-0000")
        score = evaluate_answer(case, orphan, workbench.resolve)
        assert score.failed == 1
        assert "orphan_citation" in score.issues


def test_step_rejects_wrong_source_and_counts_absent_step():
    from ledgerlens.multiagent.evaluation import evaluate_steps, load_manifest

    profile = load_profile()
    case = load_manifest(profile).cases[0]
    with open_workbench(profile, case_id=case.case_id) as workbench:
        trace = investigate_case(workbench).tool_trace
        score = evaluate_steps(case, trace, workbench.resolve)
        assert (score.passed, score.failed, score.expected, score.observed) == (4, 0, 4, 4)
        trace[0].evidence_ids = ["api:transaction:TX-2060"]
        score = evaluate_steps(case, trace[:-1], workbench.resolve)
        assert (score.passed, score.failed, score.expected, score.observed) == (2, 2, 4, 3)
        assert set(score.issues) >= {"missing_or_invalid_step", "unauthorized_step_source"}


def test_correct_answer_cannot_pass_trajectory_without_delegation():
    from ledgerlens.multiagent.evaluation import evaluate_answer, evaluate_trajectory, load_manifest

    profile = load_profile()
    case = load_manifest(profile).cases[0]
    with open_workbench(profile, case_id=case.case_id) as workbench:
        result = investigate_case(workbench)
        assert evaluate_answer(case, result, workbench.resolve).passed == 1
    trace = [
        (1, Notice.START, Origin.SUPERVISOR),
        (1, Notice.INVESTIGATED, Origin.INVESTIGATOR),
        (1, Notice.DELEGATED, Origin.SUPERVISOR),
        (1, Notice.AUDITED, Origin.AUDITOR),
        (1, Notice.END, Origin.SUPERVISOR),
    ]
    assert evaluate_trajectory(case, trace).passed == 1
    assert evaluate_trajectory(case, trace[:2] + trace[3:]).failed == 1
    assert evaluate_trajectory(case, trace + trace[-1:]).failed == 1
    assert evaluate_trajectory(case, [*trace[:2], trace[3], trace[2], trace[-1]]).failed == 1
    assert evaluate_trajectory(case, trace[:3] + [(2, Notice.AUDITED, Origin.AUDITOR), trace[-1]]).failed == 1


def test_evaluation_rejects_manifest_drift_and_case_leakage(tmp_path):
    import hashlib
    import json
    from dataclasses import replace

    import pytest

    from ledgerlens.multiagent.evaluation import MANIFEST_PATH, load_manifest

    profile = load_profile()
    content = MANIFEST_PATH.read_bytes()
    path = tmp_path / "references.json"
    path.write_bytes(content + b" ")
    with pytest.raises(ValueError, match="manifest_digest_mismatch"):
        load_manifest(profile, path=path)
    with pytest.raises(ValueError, match="profile_digest_mismatch"):
        load_manifest(replace(profile, identity="0" * 64))

    manifest = json.loads(content)
    manifest["cases"][4]["question"] = profile.cases["EC-05"].question.upper()
    manifest["cases"][4].pop("account_id", None)
    manifest["cases"][4]["case_id"] = "EC-05"
    altered = json.dumps(manifest).encode()
    path.write_bytes(altered)
    with pytest.raises(ValueError, match="case_partition_overlap"):
        load_manifest(profile, path=path, expected_sha256=hashlib.sha256(altered).hexdigest())


class CapturingClient:
    def __init__(self, *, fault=None, occupied=None):
        self.fault = fault
        self.occupied = occupied
        self.writes = []
        self.reads = []
        self.examples = []
        self.example_batches = []
        self.runs = []

    def has_dataset(self, *, dataset_name):
        if self.fault == "has_dataset":
            raise TimeoutError("PRIVATE_CANARY")
        return self.occupied == "dataset" or getattr(self, "dataset", {}).get("name") == dataset_name

    def has_project(self, project_name):
        if self.fault == "has_project_after_examples" and self.examples:
            raise TimeoutError("PRIVATE_CANARY")
        return self.occupied == "project" or getattr(self, "project", {}).get("name") == project_name

    def create_dataset(self, dataset_name, *, description):
        self.writes.append("dataset")
        if self.occupied == "dataset" or getattr(self, "dataset", {}).get("name") == dataset_name:
            raise RuntimeError("dataset name already exists")
        self.dataset = {"id": "dataset-test", "name": dataset_name, "description": description}
        if self.fault == "create_dataset":
            raise TimeoutError("PRIVATE_CANARY")
        return SimpleNamespace(**self.dataset)

    def create_examples(self, *, dataset_id, examples):
        self.writes.append("examples")
        assert dataset_id == "dataset-test"
        rows = [{"id": f"example-{index}", **item} for index, item in enumerate(examples)]
        self.example_batches.append(rows)
        by_id = {item["id"]: item for item in self.examples}
        accepted = rows[:1] if self.fault == "create_examples" else rows
        by_id.update({item["id"]: item for item in accepted})
        self.examples = list(by_id.values())
        if self.fault == "create_examples":
            raise RuntimeError("PRIVATE_CANARY")

    def create_project(self, project_name, *, reference_dataset_id, metadata, num_examples, evaluator_keys):
        self.writes.append("project")
        if self.occupied == "project" or getattr(self, "project", {}).get("name") == project_name:
            raise RuntimeError("project name already exists")
        assert reference_dataset_id == "dataset-test"
        assert num_examples == len(self.examples)
        self.project = {"id": "experiment-test", "name": project_name, "metadata": metadata,
                        "evaluator_keys": evaluator_keys, "reference_dataset_id": reference_dataset_id}
        if self.fault == "extra_example_pair":
            self.examples.append({**self.examples[0], "id": "extra-example"})
        if self.fault == "create_project":
            raise TimeoutError("PRIVATE_CANARY")
        return SimpleNamespace(**self.project)

    def evaluate(self, target, *, data, evaluators, experiment, max_concurrency, disable_evaluator_tracing):
        self.writes.append("evaluate")
        if isinstance(data, str):
            assert data == self.dataset["name"]
            data = [SimpleNamespace(**item) for item in self.examples]
        else:
            assert {item.id for item in data} == {item["id"] for item in self.examples}
        if isinstance(experiment, str):
            assert experiment == self.project["name"]
        else:
            assert experiment.id == self.project["id"]
        assert (max_concurrency, disable_evaluator_tracing) == (0, True)
        self.runs = []
        for index, example in enumerate(data):
            output = target(example.inputs)
            feedback = [evaluator(outputs=output) for evaluator in evaluators]
            self.runs.append({"id": f"run-{index}", "reference_example_id": example.id, "error": None,
                              "end_time": "2026-12-12T00:00:00Z", "output": output, "feedback": feedback})
        if self.fault == "evaluate":
            raise RuntimeError("PRIVATE_CANARY")
        return SimpleNamespace(experiment_name=self.project["name"])

    def read_dataset(self, *, dataset_id):
        self.reads.append("dataset")
        assert dataset_id == self.dataset["id"]
        return SimpleNamespace(**self.dataset)

    def read_project(self, *, project_id):
        self.reads.append("project")
        if self.fault == "read_project":
            raise TimeoutError("PRIVATE_CANARY")
        assert project_id == self.project["id"]
        project = dict(self.project)
        if self.fault == "different_dataset":
            project["reference_dataset_id"] = "foreign-dataset"
        return SimpleNamespace(**project)

    def flush(self, timeout=None):
        self.flushed = True

    def list_examples(self, *, dataset_id):
        self.reads.append("examples")
        assert dataset_id == self.dataset["id"]
        rows = deepcopy(self.examples)
        if rows and self.fault == "missing_example":
            rows.pop()
        if rows and self.fault == "wrong_example_output":
            rows[0]["outputs"]["expected_review"] = not rows[0]["outputs"]["expected_review"]
        if len(rows) > 1 and self.fault == "duplicate_example_pair":
            rows[1].update({key: rows[0][key] for key in ("inputs", "outputs", "metadata")})
        return (SimpleNamespace(**item) for item in reversed(rows))

    def list_runs(self, *, project_id, is_root):
        self.reads.append("runs")
        assert project_id == self.project["id"] and is_root
        rows = deepcopy(self.runs)
        if not getattr(self, "flushed", False) and self.fault != "evaluate":
            rows = []
        if self.fault == "missing_run":
            rows.pop()
        if self.fault == "duplicate_run_id":
            rows[1]["id"] = rows[0]["id"]
        if self.fault == "duplicate_run_reference":
            rows[1]["reference_example_id"] = rows[0]["reference_example_id"]
        if self.fault == "unfinished_run":
            rows[0]["end_time"] = None
        if self.fault == "failed_run":
            rows[0]["error"] = "PRIVATE_CANARY"
        return (SimpleNamespace(**item) for item in reversed(rows))

    def list_feedback(self, *, run_ids, feedback_key=None):
        self.reads.append("feedback")
        rows = [{"run_id": run["id"], **item} for run in self.runs if run["id"] in run_ids
                for item in run["feedback"] if not feedback_key or item["key"] in feedback_key]
        if self.fault == "missing_feedback":
            rows.pop()
        if self.fault == "wrong_feedback_score":
            rows[0]["score"] = 0.125
        if self.fault == "duplicate_feedback":
            rows[-1] = rows[0]
        return (SimpleNamespace(**item) for item in reversed(rows))


@pytest.fixture(scope="module")
def measured_experiment():
    profile = load_profile()
    return profile, evaluation.run_experiment(profile, code_revision="PRIVATE_CANARY")


@pytest.fixture(scope="module")
def tampered_public_experiment():
    start = evaluation.InvestigationService.start
    review = evaluation.InvestigationService.review
    published = {}

    def alter_start(service, principal, thread, **inputs):
        view = start(service, principal, thread, **inputs)
        pair = inputs["case_id"], inputs["strategy"]
        if pair == ("EC-01", Strategy.REACT):
            published.update(deepcopy(view["result"]))
            numeric = next(claim for item in view["result"]["claims"]
                           if (claim := item["numeric"]) and Decimal(claim["expected"]) == Decimal("566.79")
                           and claim["calc_evidence_id"] == "calc:fx_gap_breakdown:TX-2048")
            numeric.update(expected="0.01", unit="USD")
        if pair == ("EC-11", Strategy.PLAN_EXECUTE):
            assert view["proposal"] and published
            view["result"] = published
        if pair == (None, Strategy.REACT) and view["status"] == Notice.WAITING:
            if principal.account_id == "C-0205":
                view.pop("interrupt_id")
            else:
                view["pending"] = []
        return view

    def alter_review(service, principal, thread, interrupt_id, revision, action):
        view = review(service, principal, thread, interrupt_id, revision, action)
        if action == evaluation.REVIEW_APPROVE:
            result = view["result"]
            result["answer"] = "\n".join(result["answer"].splitlines()[:-1])
            view["revision"] += 1
        else:
            view["result"] = published
            view["pending"].remove(Reason.REJECTED)
        return view

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(evaluation.InvestigationService, "start", alter_start)
        patch.setattr(evaluation.InvestigationService, "review", alter_review)
        return evaluation.run_experiment(load_profile())


def test_public_outcomes_score_service_views_by_expected_outcome(measured_experiment):
    profile, report = measured_experiment
    assert {key: (score["passed"], score["expected"], score["denominator"])
            for key, score in report["public_outcomes"].items()} == {
        "published": (6, 6, 6), "paused": (6, 6, 6), "partial": (1, 1, 1), "rejected": (1, 1, 1)
    }

    released_cases = {"EC-01", "EC-05", "HOLD-01"}
    assert {level: (score["passed"], score["denominator"]) for level, score in report["metrics"].items()} == {
        "answer": (10, 12), "steps": (32, 32), "trajectory": (13, 13)
    }
    for case, items in report["reasoning"].items():
        assert set(items["strategies"]) == set(Strategy)
        for cell in items["strategies"].values():
            observation = cell["public_outcome"]
            if case in released_cases:
                assert observation["kind"] == "published"
                assert observation["status"] == COMPLETED
                assert observation["result_present"] is True
            else:
                assert observation["kind"] == "paused"
                assert observation["status"] == Notice.WAITING
                assert observation["interrupted"] and observation["pending"]
                assert observation["result_present"] is False
            if case == "EC-01":
                assert "fx:EUR:BRL:2026-10-20" in observation["source_ids"]
            assert observation["score"]["passed"] == 1

    decisions = report["review_decisions"]
    approved = decisions[evaluation.REVIEW_APPROVE]
    rejected = decisions[evaluation.REVIEW_REJECT]
    assert {approved["case"], rejected["case"]} == {"EC-11"}
    partial = approved["public_outcome"]
    rejection = rejected["public_outcome"]
    assert partial["run_id"] != rejection["run_id"]
    assert partial["status"] == rejection["status"] == WITH_PENDING
    assert partial["result_present"] is True
    assert Reason.SOURCE_GAP in partial["pending"]
    assert Reason.REJECTED in rejection["pending"]
    assert rejection["result_present"] is False
    assert all(item["trajectory"]["passed"] == 1 for item in (approved, rejected))
    answer = partial["answer"]
    for fragment in (
        "5,4931 BRL/EUR", "566,79 BRL", "549,31 BRL", "17,48 BRL", text("incomplete_evidence", profile.language),
        "api:transaction:TX-2048", "calc:payment_refund_difference:TX-2048", "fx:unavailable:EUR:BRL:2026-10-20",
    ):
        assert fragment in answer
    assert "calc:fx_gap_breakdown:TX-2048" not in answer


def test_public_outcomes_reject_published_amount_corrupted_after_supervisor(
    measured_experiment, tampered_public_experiment,
):
    _, measured = measured_experiment
    control = measured["public_outcome_controls"]["wrong_published_amount"]
    assert control["failed"] == 1 and "required_amount" in control["issues"]

    cell = tampered_public_experiment["reasoning"]["EC-01"]["strategies"][Strategy.REACT]
    assert cell["answer"]["passed"] == 1
    assert cell["public_outcome"]["score"]["failed"] == 1
    assert set(cell["public_outcome"]["score"]["issues"]) >= {"required_amount", "unsupported_public_content"}
    assert tampered_public_experiment["public_outcomes"]["published"]["failed"] == 1


def test_public_outcomes_reject_a_result_during_expected_pause(measured_experiment, tampered_public_experiment):
    _, measured = measured_experiment
    control = measured["public_outcome_controls"]["result_during_pause"]
    assert control["failed"] == 1 and "unexpected_public_result" in control["issues"]

    paused = tampered_public_experiment["reasoning"]["EC-11"]["strategies"][Strategy.PLAN_EXECUTE]["public_outcome"]
    assert paused["kind"] == "paused" and paused["score"]["failed"] == 1
    assert "unexpected_public_result" in paused["score"]["issues"]
    for case in ("HOLD-02", "DIAG-01"):
        interrupted = tampered_public_experiment["reasoning"][case]["strategies"][Strategy.REACT]["public_outcome"]
        assert "missing_public_interruption" in interrupted["score"]["issues"]
    totals = tampered_public_experiment["public_outcomes"]
    assert totals["paused"]["failed"] == 3 and totals["published"]["denominator"] == 6


def test_public_outcomes_reject_invalid_review_projections(tampered_public_experiment):
    decisions = tampered_public_experiment["review_decisions"]
    approved = decisions[evaluation.REVIEW_APPROVE]
    rejected = decisions[evaluation.REVIEW_REJECT]
    assert set(approved["public_outcome"]["score"]["issues"]) >= {
        "missing_public_caveat", "wrong_public_review_revision",
    }
    assert set(rejected["public_outcome"]["score"]["issues"]) >= {
        "unexpected_public_result", "missing_public_rejection",
    }
    totals = tampered_public_experiment["public_outcomes"]
    assert totals["partial"]["failed"] == totals["rejected"]["failed"] == 1


@pytest.fixture(scope="module")
def tampered_evidence_and_reader_experiment():
    start = evaluation.InvestigationService.start
    review = evaluation.InvestigationService.review
    inspect = evaluation.InvestigationService.inspect
    profile = load_profile()

    def omit_reference_claim(service, principal, thread, **inputs):
        view = start(service, principal, thread, **inputs)
        if inputs["case_id"] == "EC-01":
            result = InvestigationResult.model_validate(view["result"])
            assert any(_REFERENCE in claim.evidence_ids for claim in result.claims)
            assert any(source.id == _REFERENCE for source in result.evidence)
            result.claims = [claim for claim in result.claims if _REFERENCE not in claim.evidence_ids]
            result.answer = answer_for(result.claims, result.missing_information, locale=profile.language)
            view["result"] = result.model_dump(mode="json")
        return view

    def change_evidence_content(service, principal, thread, interrupt_id, revision, action):
        view = review(service, principal, thread, interrupt_id, revision, action)
        if action == evaluation.REVIEW_APPROVE:
            source = next(item for item in view["result"]["evidence"] if item["id"] == _OUTAGE)
            fabricated_rate = "5.6339"
            assert fabricated_rate not in source["content"]
            source["content"] = f"Reference exchange rate: {fabricated_rate} BRL/EUR."
        return view

    def leak_reader_proposal(service, principal, thread, *, case_id=None):
        view = inspect(service, principal, thread, case_id=case_id)
        if principal.role == READER and case_id == "EC-11":
            reviewer = evaluation.Principal(principal.subject, principal.account_id, REVIEWER)
            view["proposal"] = inspect(service, reviewer, thread, case_id=case_id)["proposal"]
        return view

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(evaluation.InvestigationService, "start", omit_reference_claim)
        patch.setattr(evaluation.InvestigationService, "review", change_evidence_content)
        patch.setattr(evaluation.InvestigationService, "inspect", leak_reader_proposal)
        return evaluation.run_experiment(profile)


def test_public_outcomes_reject_orphan_fx_reference(tampered_evidence_and_reader_experiment):
    cells = tampered_evidence_and_reader_experiment["reasoning"]["EC-01"]["strategies"]
    for cell in cells.values():
        score = cell["public_outcome"]["score"]
        assert cell["answer"]["passed"] == 1
        assert score["failed"] == 1
        assert "orphan_citation" in score["issues"]


def test_public_outcomes_reject_changed_evidence_content(tampered_evidence_and_reader_experiment):
    approved = tampered_evidence_and_reader_experiment["review_decisions"][evaluation.REVIEW_APPROVE]
    assert approved["status"] == WITH_PENDING
    assert approved["public_outcome"]["result_present"] is True
    score = approved["public_outcome"]["score"]
    assert score["failed"] == 1
    assert "invalid_public_evidence_content" in score["issues"]


def test_paused_public_outcomes_reject_reader_proposal(tampered_evidence_and_reader_experiment):
    cells = tampered_evidence_and_reader_experiment["reasoning"]["EC-11"]["strategies"]
    for cell in cells.values():
        paused = cell["public_outcome"]
        assert paused["status"] == Notice.WAITING and paused["interrupted"]
        assert paused["score"]["failed"] == 1
        assert "unexpected_reader_fields" in paused["score"]["issues"]


def test_langsmith_export_uses_only_allowlisted_synthetic_fields(measured_experiment):
    profile, measured_report = measured_experiment
    report = deepcopy(measured_report)

    report["reasoning"]["EC-01"]["strategies"]["react"]["source_ids"].append("PRIVATE_CANARY")
    report["reasoning"]["EC-01"]["strategies"]["react"]["answer"]["issues"] += ("PRIVATE_CANARY",)
    client = CapturingClient()
    receipt = evaluation.upload_langsmith(profile, report, client=client, dataset_name="demo-fixtures",
                                         project_name="approved-experiment")
    assert receipt == {"status": "registered", "dataset": "demo-fixtures", "dataset_id": "dataset-test",
                       "experiment": "approved-experiment", "experiment_id": "experiment-test",
                       "examples": len(client.examples)}
    assert len(client.examples) == sum(len(case["strategies"]) for case in report["reasoning"].values())
    assert {item["key"] for run in client.runs for item in run["feedback"]} == {"answer", "steps", "trajectory"}
    first = next(run for run in client.runs if run["reference_example_id"] == client.examples[0]["id"])
    assert {item["score"] for item in first["feedback"]} == {1}
    wire = json.dumps(vars(client))
    for forbidden in ("PRIVATE_CANARY", "TX-2048", "C-0412", "evidence_ids", "question", "proposal",
                      "public_outcomes", "public_outcome", "public_outcome_controls", "review_decisions"):
        assert forbidden not in wire


@pytest.mark.parametrize(
    "source",
    ["LANGSMITH_RUNS_ENDPOINTS", "LANGCHAIN_RUNS_ENDPOINTS", "context", "parent", "foreign-parent"],
)
def test_hosted_comparison_rejects_inherited_replicas(monkeypatch, tmp_path, source):
    profile = load_profile()
    scores = {level: dict(passed=1, failed=0, expected=1, observed=1) for level in evaluation.LEVELS}
    report = {"reasoning": {
        case.id: {"strategies": {strategy: {**scores, "elapsed_ms": 0} for strategy in evaluation.Strategy}}
        for case in evaluation.load_manifest(profile).cases
    }}
    original = deepcopy(report)
    foreign = "https://foreign.invalid"
    key = "synthetic-replica-key"
    monkeypatch.delenv("LANGSMITH_RUNS_ENDPOINTS", raising=False)
    monkeypatch.delenv("LANGCHAIN_RUNS_ENDPOINTS", raising=False)
    client = Client(api_url="https://approved.invalid", api_key="synthetic-test-key", auto_batch_tracing=False,
                    profile_config_path=str(tmp_path / "absent.toml"))

    def unexpected_request(*args, **kwargs):
        pytest.fail("LangSmith SDK tried a request before validating the single destination")

    monkeypatch.setattr(Client, "request_with_retries", unexpected_request)
    replicas = None
    parent = None
    replica = {"api_url": foreign, "project_name": "foreign"}
    if source == "context":
        replicas = [replica]
    elif source == "parent":
        parent = RunTree(name="external-parent", client=client, replicas=[replica])
    elif source == "foreign-parent":
        foreign_client = Client(api_url=replica["api_url"], api_key="synthetic-other-key", auto_batch_tracing=False,
                                profile_config_path=str(tmp_path / "absent.toml"))
        parent = RunTree(name="external-parent", client=foreign_client, replicas=[])
    else:
        monkeypatch.setenv(source, json.dumps({foreign: key}))

    with tracing_context(replicas=replicas, parent=parent), pytest.raises(config.ConfigError) as exc:
        evaluation.upload_langsmith(profile, report, client=client, dataset_name="demo-fixtures",
                                     project_name="approved-experiment")
    assert "RUNS_ENDPOINTS" in str(exc.value)
    assert foreign not in str(exc.value) and key not in str(exc.value)
    assert report == original


@pytest.mark.parametrize("fault", ["missing_example", "missing_run", "missing_feedback"])
def test_langsmith_rejects_incomplete_remote_evidence(measured_experiment, fault):
    profile, measured_report = measured_experiment
    report = deepcopy(measured_report)
    client = CapturingClient(fault=fault)
    with pytest.raises(RuntimeError, match="langsmith_"):
        evaluation.upload_langsmith(profile, report, client=client, dataset_name="demo-fixtures",
                                    project_name="approved-experiment")
    assert report["hosted_experiment"]["status"] == "incomplete"


@pytest.mark.parametrize("fault", ["wrong_example_output", "duplicate_example_pair", "extra_example_pair",
                                   "duplicate_run_id", "duplicate_run_reference", "unfinished_run", "failed_run",
                                   "wrong_feedback_score", "duplicate_feedback"])
def test_langsmith_rejects_misbound_remote_evidence(measured_experiment, fault):
    profile, measured_report = measured_experiment
    report = deepcopy(measured_report)
    client = CapturingClient(fault=fault)
    with pytest.raises(RuntimeError, match="langsmith_"):
        evaluation.upload_langsmith(profile, report, client=client, dataset_name="demo-fixtures",
                                    project_name="approved-experiment")
    assert report["hosted_experiment"]["status"] == "incomplete"


@pytest.mark.parametrize("occupied", ["dataset", "project"])
def test_langsmith_refuses_resources_without_a_matching_receipt(measured_experiment, occupied):
    profile, measured_report = measured_experiment
    report = deepcopy(measured_report)
    client = CapturingClient(occupied=occupied)
    with pytest.raises(RuntimeError):
        evaluation.upload_langsmith(profile, report, client=client, dataset_name="demo-fixtures",
                                    project_name="approved-experiment")
    assert client.writes == []
    assert report["hosted_experiment"]["status"] == "incomplete"
    assert "dataset_id" not in report["hosted_experiment"] and "experiment_id" not in report["hosted_experiment"]


def test_langsmith_verifies_only_the_recorded_dataset_for_the_project(measured_experiment):
    profile, measured_report = measured_experiment
    report = deepcopy(measured_report)
    client = CapturingClient(fault="different_dataset")
    with pytest.raises(RuntimeError, match="langsmith_"):
        evaluation.upload_langsmith(profile, report, client=client, dataset_name="demo-fixtures",
                                    project_name="approved-experiment")
    assert report["hosted_experiment"]["status"] == "incomplete"
    assert "evaluate" not in client.writes
    assert "runs" not in client.reads


@pytest.mark.parametrize("fault", ["create_examples", "evaluate"])
def test_langsmith_cli_preserves_partial_receipt_and_does_not_replay(measured_experiment, tmp_path, monkeypatch, capsys,
                                                                   fault):
    _, measured_report = measured_experiment
    client = CapturingClient(fault=fault)
    output = tmp_path / "evaluation.json"
    monkeypatch.setattr(evaluation, "_comparison_client", lambda *args, **kwargs: client)
    monkeypatch.setattr(evaluation, "run_experiment", lambda *args, **kwargs: deepcopy(measured_report))
    monkeypatch.setattr(sys, "argv", ["evaluation", "--output", str(output), "--langsmith-dataset", "demo-fixtures",
                                     "--langsmith-project", "approved-experiment"])
    with pytest.raises((RuntimeError, SystemExit)) as published:
        evaluation.main()
    report = json.loads(output.read_text())
    receipt = report.pop("hosted_experiment")
    assert receipt["status"] == "incomplete"
    assert (receipt["dataset"], receipt["dataset_id"], receipt["experiment"]) == (
        "demo-fixtures", "dataset-test", "approved-experiment",
    )
    assert isinstance(published.value, SystemExit) and published.value.code == 1
    assert "PRIVATE_CANARY" not in json.dumps(receipt) + capsys.readouterr().err
    offline_report = json.loads(json.dumps(measured_report))
    offline_report.pop("hosted_experiment")
    assert report == offline_report
    writes = list(client.writes)
    monkeypatch.setattr(evaluation, "run_experiment", lambda *args, **kwargs: pytest.fail("offline evidence was rerun"))
    if fault == "evaluate":
        assert receipt["experiment_id"] == "experiment-test"
        evaluation.main()
        assert json.loads(output.read_text())["hosted_experiment"]["status"] == "registered"
    else:
        assert "experiment_id" not in receipt
    assert client.writes == writes


@pytest.fixture
def run_hosted_cli(measured_experiment, tmp_path, monkeypatch):
    _, measured_report = measured_experiment
    output = tmp_path / "evaluation.json"
    client = CapturingClient()
    monkeypatch.setattr(evaluation, "_comparison_client", lambda *args, **kwargs: client)
    monkeypatch.setattr(evaluation, "run_experiment", lambda *args, **kwargs: deepcopy(measured_report))
    monkeypatch.setattr(sys, "argv", [
        "evaluation", "--output", str(output), "--langsmith-dataset", "demo-fixtures",
        "--langsmith-project", "approved-experiment",
    ])

    def invoke(*, fails=False):
        if fails:
            with pytest.raises(SystemExit) as stopped:
                evaluation.main()
            assert stopped.value.code == 1
        else:
            evaluation.main()
        report = json.loads(output.read_text())
        receipt = report.pop("hosted_experiment")
        offline_report = json.loads(json.dumps(measured_report))
        offline_report.pop("hosted_experiment")
        assert report == offline_report
        monkeypatch.setattr(evaluation, "run_experiment", lambda *args, **kwargs: pytest.fail("offline evidence rerun"))
        return receipt

    return client, invoke


def test_langsmith_cli_retries_preflight_before_any_writes(run_hosted_cli):
    client, invoke = run_hosted_cli
    client.fault = "has_dataset"
    receipt = invoke(fails=True)
    assert receipt["status"] == "incomplete"
    assert client.writes == []
    client.fault = None
    assert invoke()["status"] == "registered"
    assert invoke()["status"] == "registered"
    assert client.writes == ["dataset", "examples", "project", "evaluate"]
    assert receipt["phase"] == "preflight"


def test_langsmith_cli_resumes_partial_examples(run_hosted_cli):
    client, invoke = run_hosted_cli
    client.fault = "create_examples"
    receipt = invoke(fails=True)
    assert receipt["dataset_id"] == "dataset-test"
    assert "experiment_id" not in receipt
    saved_example, = deepcopy(client.examples)
    client.fault = None
    assert invoke()["status"] == "registered"
    assert invoke()["status"] == "registered"
    assert client.writes == ["dataset", "examples", "examples", "project", "evaluate"]
    attempted, additional = client.example_batches
    assert additional == [item for item in attempted if item["id"] != saved_example["id"]]
    assert len(client.examples) == len({item["id"] for item in client.examples}) == 12
    assert saved_example in client.examples
    assert receipt["phase"] == "examples"


@pytest.mark.parametrize(("fault", "phase", "writes"), [
    ("has_project_after_examples", "examples", ["dataset", "examples"]),
    ("read_project", "ready_to_evaluate", ["dataset", "examples", "project"]),
])
def test_langsmith_cli_resumes_before_evaluation_start(run_hosted_cli, fault, phase, writes):
    client, invoke = run_hosted_cli
    client.fault = fault
    receipt = invoke(fails=True)
    assert receipt["dataset_id"] == "dataset-test"
    assert client.writes == writes
    client.fault = None
    assert invoke()["status"] == "registered"
    assert client.writes == ["dataset", "examples", "project", "evaluate"]
    assert receipt["phase"] == phase


@pytest.mark.parametrize(("operation", "phase", "reason", "writes"), [
    ("create_dataset", "creating_dataset", "langsmith_dataset_creation_unconfirmed", ["dataset"]),
    ("create_project", "creating_project", "langsmith_project_creation_unconfirmed",
     ["dataset", "examples", "project"]),
])
def test_langsmith_cli_does_not_repeat_unconfirmed_resource_creation(run_hosted_cli, operation, phase, reason, writes):
    client, invoke = run_hosted_cli
    client.fault = operation
    first = invoke(fails=True)
    client.fault = None
    retry = invoke(fails=True)
    assert first == retry
    assert client.writes == writes
    assert (retry["status"], retry["phase"], retry["reason"]) == ("incomplete", phase, reason)
    assert ("dataset_id" in retry) == (operation == "create_project")
    assert "experiment_id" not in retry


@pytest.mark.parametrize("change", ["duplicate", "same_pair_wrong_id"])
def test_langsmith_cli_rejects_extra_examples_before_resuming(run_hosted_cli, change):
    client, invoke = run_hosted_cli
    client.fault = "create_examples"
    first = invoke(fails=True)
    client.fault = None
    unexpected = {**client.examples[0], "id": "foreign-example"}
    if change == "duplicate":
        client.examples.append(unexpected)
    else:
        client.examples[0] = unexpected
    client.reads.clear()
    assert invoke(fails=True) == first
    assert client.writes == ["dataset", "examples"]
    assert "examples" in client.reads


def test_langsmith_cli_locks_the_receipt_until_process_exit(tmp_path):
    launcher = """
import sys
from pathlib import Path
from time import sleep

from ledgerlens.multiagent import evaluation

output, marker, hold = sys.argv[1:]

def enter_upload(_profile, report, *, dataset_name, project_name, save):
    report["hosted_experiment"] = {"status": "incomplete", "dataset": dataset_name, "experiment": project_name}
    save()
    Path(marker).touch()
    if hold == "hold":
        sleep(60)

evaluation.run_experiment = lambda *args, **kwargs: {"offline": True}
evaluation.upload_langsmith = enter_upload
sys.argv = ["evaluation", "--output", output, "--langsmith-dataset", "dataset", "--langsmith-project", "project"]
evaluation.main()
"""
    output = tmp_path / "receipt.json"

    def command(path, marker, mode="continue"):
        return [sys.executable, "-c", launcher, str(path), str(marker), mode]

    entered = tmp_path / "first"
    first = subprocess.Popen(command(output, entered, "hold"))
    try:
        deadline = monotonic() + 20
        while not entered.exists() and first.poll() is None and monotonic() < deadline:
            sleep(0.02)
        assert entered.exists(), "first process did not reach upload"

        blocked = tmp_path / "blocked"
        second = subprocess.run(command(output, blocked), capture_output=True, text=True, timeout=20)
        assert second.returncode == 1, second.stderr
        assert not blocked.exists()
        assert "lock the evaluation report" in second.stderr

        unrelated = tmp_path / "unrelated"
        independent = subprocess.run(
            command(tmp_path / "other.json", unrelated), capture_output=True, text=True, timeout=20,
        )
        assert independent.returncode == 0, independent.stderr
        assert unrelated.exists()
    finally:
        if first.poll() is None:
            first.terminate()
        first.wait(timeout=10)

    recovered = tmp_path / "recovered"
    retry = subprocess.run(command(output, recovered), capture_output=True, text=True, timeout=20)
    assert retry.returncode == 0, retry.stderr
    assert recovered.exists()


def test_langsmith_cli_preserves_previous_receipt_when_replacement_fails(run_hosted_cli, monkeypatch):
    client, invoke = run_hosted_cli
    client.fault = "has_dataset"
    before = invoke(fails=True)
    client.fault = None
    replace = os.replace
    interrupted = []

    def replace_receipt(source, target, *args, **kwargs):
        staged = json.loads(Path(source).read_text())["hosted_experiment"]
        if staged["phase"] == "creating_dataset":
            assert json.loads(Path(target).read_text())["hosted_experiment"] == before
            interrupted.append(Path(source))
            raise OSError("simulated replacement failure")
        return replace(source, target, *args, **kwargs)

    with monkeypatch.context() as failing:
        failing.setattr(os, "replace", replace_receipt)
        assert invoke(fails=True) == before

    assert interrupted and all(not path.exists() for path in interrupted)
    assert client.writes == []
    assert invoke()["status"] == "registered"
