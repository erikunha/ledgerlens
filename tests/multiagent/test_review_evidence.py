"""Verify the displayed refund facts against the bundled synthetic ledger."""

import pytest

from app.review_evidence import review_facts
from ledgerlens.multiagent.profile import load_profile

TRANSACTION = "api:transaction:TX-2048"
BREAKDOWN = "calc:fx_gap_breakdown:TX-2048"
DIFFERENCE = "calc:payment_refund_difference:TX-2048"
QUOTE = "fx:EUR:BRL:2026-10-20"
UNAVAILABLE = "fx:unavailable:EUR:BRL:2026-10-20"


@pytest.fixture(scope="module")
def profile():
    return load_profile()


def test_verified_refund_values(profile):
    assert review_facts(profile, "EC-01", [TRANSACTION, BREAKDOWN, QUOTE]) == {
        "kind": "refund",
        "transaction_id": "TX-2048",
        "currency": "EUR",
        "amount": "€ 100,00",
        "paid_on": "15/10/2026",
        "paid_rate": "5,6679 BRL/EUR",
        "paid": "R$ 566,79",
        "refunded_on": "20/10/2026",
        "refunded_rate": "5,4931 BRL/EUR",
        "refunded": "R$ 549,31",
        "gap": "R$ 17,48",
        "missing_rate": False,
        "reference_rate": "5,6339 BRL/EUR",
        "rate_move": "R$ 3,40",
        "markup": "R$ 14,08",
        "markup_pct": "2,50%",
    }


@pytest.mark.parametrize("extra_refs", [[], [BREAKDOWN, QUOTE]])
def test_missing_rate_shows_gross_facts_only(profile, extra_refs):
    facts = review_facts(profile, "EC-11", [TRANSACTION, DIFFERENCE, UNAVAILABLE, *extra_refs])
    assert facts == {
        "kind": "refund",
        "transaction_id": "TX-2048",
        "currency": "EUR",
        "amount": "€ 100,00",
        "paid_on": "15/10/2026",
        "paid_rate": "5,6679 BRL/EUR",
        "paid": "R$ 566,79",
        "refunded_on": "20/10/2026",
        "refunded_rate": "5,4931 BRL/EUR",
        "refunded": "R$ 549,31",
        "gap": "R$ 17,48",
        "missing_rate": True,
    }


@pytest.mark.parametrize(
    ("case_id", "evidence_ids"),
    [
        ("EC-01", [BREAKDOWN, QUOTE]),
        ("EC-01", [TRANSACTION, QUOTE]),
        ("EC-01", [TRANSACTION, BREAKDOWN]),
        ("EC-01", ["api:transaction:TX-2060", "calc:payment_refund_difference:TX-2060"]),
        ("EC-05", [TRANSACTION, BREAKDOWN, QUOTE]),
        ("EC-11", [TRANSACTION, BREAKDOWN, QUOTE]),
        ("unknown", [TRANSACTION, BREAKDOWN, QUOTE]),
    ],
)
def test_unverified_or_out_of_case_evidence_is_omitted(profile, case_id, evidence_ids):
    assert review_facts(profile, case_id, evidence_ids) is None


@pytest.mark.parametrize("language", ["en", "pt-BR"])
def test_comparison_preserves_other_audit_issues(profile, monkeypatch, language):
    from app import case_review as panel
    from ledgerlens.multiagent.state import WITH_PENDING, Notice, Reason

    labels = panel.CATALOGS[language]
    monkeypatch.setattr(panel, "language", lambda: language)
    output = []
    monkeypatch.setattr(panel.st, "html", output.append)
    # The unavailable quote has its own record. The other transaction does not exist.
    refs = [TRANSACTION, DIFFERENCE, UNAVAILABLE, "api:transaction:TX-0000"]
    facts = review_facts(profile, "EC-11", refs, language=language)
    view = {
        "revision": 1,
        "status": Notice.WAITING,
        "interrupt_id": "i",
        "pending": [Reason.MISSING, Reason.NUMBER],
    }
    panel._review_content(view, [], facts)
    rendered = " ".join(output)
    assert rendered.count(labels["missing_title"]) == 1
    assert rendered.count(labels["missing_body"].format(date=facts["refunded_on"])) == 1
    assert rendered.count(labels["reasons"][Reason.NUMBER]) == 1
    assert rendered.count(labels["reasons"][Reason.MISSING]) == 1

    output.clear()
    view.update(status=WITH_PENDING, pending=[Reason.REJECTED])
    panel._review_content(view, [], facts)
    assert labels["rejected_info"] in " ".join(output)
