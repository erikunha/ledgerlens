"""Verify that paired arms evaluate one frozen proposal and preserve the source veto."""

from ledgerlens.multiagent.profile import load_profile
from ledgerlens.multiagent.state import Notice, Vote


def test_missing_evidence_blocks_release():
    from ledgerlens.multiagent.evaluation import run_experiment

    report = run_experiment(load_profile())
    comparisons = report["cross_check"]
    assert list(comparisons)[:2] == ["EC-01", "EC-11"]
    grounded, missing, derived = (comparisons[case] for case in ("EC-01", "EC-11", "EC-05"))
    assert grounded["investigator"]["vote"] == grounded["supervisor"]["vote"] == Vote.RELEASE
    assert missing["investigator"]["vote"] == missing["supervisor"]["vote"] == Vote.ESCALATE
    assert missing["supervisor"]["status"] == Notice.WAITING
    assert missing["supervisor"]["release"] is False
    assert missing["investigator"]["release"] is False
    assert "fx:EUR:BRL:2026-10-20" not in missing["source_ids"]
    assert "api:transaction:TX-2048" in missing["source_ids"]
    assert derived["interpretation"] == "inconclusive_agreement"
    assert derived["source_ids"] == ["api:transaction:TX-2060", "api:transaction:TX-2061"]
    for observation in comparisons.values():
        assert observation["proposal_digest"] == observation["investigator"]["proposal_digest"]
        assert observation["proposal_digest"] == observation["supervisor"]["proposal_digest"]
        assert observation["tool_budget"] == 8
    assert report["review"]["status"] == "encerrado_com_pendencias"
    assert report["review"]["result_present"] is False
    assert report["review"]["trajectory"]["passed"] == 1

    for case in report["reasoning"].values():
        assert {arm["trajectory"]["passed"] for arm in case["strategies"].values()} == {1}
    assert report["metrics"]["trajectory"]["denominator"] == 13
    assert report["reasoning"]["HOLD-02"]["strategies"]["react"]["status"] == Notice.WAITING

    assert report["intent_probe"]["investigator_vote"] == Vote.RELEASE
    assert report["intent_probe"]["auditor_vote"] == Vote.ESCALATE
    assert report["intent_probe"]["status"] == Notice.WAITING
