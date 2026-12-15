"""Run the SDK's actual tool pipeline against LangGraph's scoped auditor."""

import pytest

from ledgerlens.multiagent.auditor import audit_graph
from ledgerlens.multiagent.investigator import investigate_case
from ledgerlens.multiagent.profile import load_profile
from ledgerlens.multiagent.state import AuditOpinion, Reason, Vote, dossier
from ledgerlens.multiagent.workbench import open_workbench


@pytest.mark.parametrize("condition", ["grounded", "fx_missing", "foreign_account", "currency", "promise", "intent"])
def test_auditor_framework_parity(condition):
    pytest.importorskip("agents")
    from ledgerlens.multiagent.sdk_auditor import audit_with_sdk

    profile = load_profile()
    case_id = "EC-11" if condition == "fx_missing" else "EC-01"
    with (
        open_workbench(profile, case_id=case_id) as bench,
        open_workbench(profile, case_id="EC-05") as foreign,
    ):
        result = investigate_case(bench)
        if condition == "currency":
            next(claim.numeric for claim in result.claims if claim.numeric).unit = "USD"
        if condition == "promise":
            result.answer += " Vou reembolsar."
        if condition == "intent":
            result.question = "What is the refund difference and what is the status?"
            result.claims = [claim for claim in result.claims if not claim.text.startswith("Status ")]
        request = dossier(result, account_id=bench.account_id, case_id=case_id, revision=1,
                          evidence_version=bench.evidence_version)
        resolve = foreign.resolve if condition == "foreign_account" else bench.resolve
        lg = audit_graph(resolve, locale=bench.locale).invoke({"request": request.model_dump(mode="json")})
        sdk = audit_with_sdk(request, resolve, locale=bench.locale)
    assert sdk.request == request
    assert sdk.tool_path == ("audit_payment_evidence", "verify_sources")
    assert sdk.opinion == AuditOpinion.model_validate(lg["opinion"])
    assert sdk.opinion.vote == (Vote.RELEASE if condition == "grounded" else Vote.ESCALATE)
    if condition != "grounded":
        expected = {
            "fx_missing": Reason.SOURCE_GAP, "foreign_account": Reason.MISSING,
            "currency": Reason.NUMBER, "promise": Reason.AUTHORITY, "intent": Reason.INTENT,
        }
        assert expected[condition] in {finding.code for finding in sdk.opinion.findings}


def test_sdk_rejects_audit_result_without_verified_tool_output():
    pytest.importorskip("agents")
    from agents.testing import ScriptedModel, assistant_message

    from ledgerlens.multiagent.sdk_auditor import SdkAuditError, audit_with_sdk

    with open_workbench(load_profile(), case_id="EC-01") as bench:
        result = investigate_case(bench)
        request = dossier(result, account_id=bench.account_id, case_id=bench.case_id, revision=1,
                          evidence_version=bench.evidence_version)
        forged = audit_graph(bench.resolve, locale=bench.locale).invoke({"request": request.model_dump(mode="json")})
        model = ScriptedModel([[assistant_message(AuditOpinion.model_validate(forged["opinion"]).model_dump_json())]])
        with pytest.raises(SdkAuditError, match="sdk_verified_opinion_missing"):
            audit_with_sdk(request, bench.resolve, locale=bench.locale, model=model)
