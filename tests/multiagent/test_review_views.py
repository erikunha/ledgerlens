"""Check the public agent timeline against the service's projection and revision events."""

import pytest

from app.review_views import LABELS, outcome, progress, summary, timeline
from ledgerlens.multiagent.service import ACTIVE
from ledgerlens.multiagent.state import COMPLETED, WITH_PENDING, Notice, Reason


def _event(event, revision=1):
    return {"event": event, "revision": revision}


@pytest.mark.parametrize(
    ("status", "pending", "reviewed", "answer", "expected"),
    [
        (ACTIVE, [], False, False, "interrupted"),
        (Notice.WAITING, [Reason.UNAVAILABLE], False, False, "auditor_missing"),
        (Notice.WAITING, [Reason.MISSING], False, False, "waiting"),
        (WITH_PENDING, [Reason.REJECTED], True, False, "rejected"),
        (WITH_PENDING, [Reason.UNAVAILABLE], True, False, "no_answer"),
        (WITH_PENDING, [Reason.MISSING], True, True, "partial"),
        (WITH_PENDING, [Reason.MISSING], False, False, "closed"),
        (COMPLETED, [], True, True, "approved"),
        (COMPLETED, [], False, True, "completed"),
        ("unrecognized", [], False, False, "status_error"),
    ],
)
def test_state_and_current_decision_determine_the_result(status, pending, reviewed, answer, expected):
    view = {
        "status": status,
        "revision": 2,
        "interrupt_id": "i",
        "pending": pending,
        "result": {"answer": "ok"} if answer else None,
    }
    events = [_event(Notice.REVIEWED, 2 if reviewed else 1)]
    assert outcome(view, events) == expected
    assert all(role in timeline(view, events) for role in LABELS["roles"])


def test_read_only_and_blocked_states():
    view = {"status": Notice.WAITING, "revision": 1}
    assert outcome(view, []) == "review_open"
    assert outcome({}, []) == "initial"
    assert LABELS["blocked"] in timeline({}, [], blocked=True)
    assert LABELS["review_open"] in timeline(view, [])


def test_live_progress_follows_public_events_and_new_audit():
    events = [_event(Notice.START)]
    assert LABELS["investigating"] in progress(events)
    assert LABELS["step_active"][1] in timeline({}, events, running=True)
    events.extend([_event(Notice.INVESTIGATED), _event(Notice.DELEGATED)])
    assert LABELS["auditing"] in progress(events)
    assert LABELS["step_active"][2] in timeline({}, events, running=True)
    events.extend([_event(Notice.AUDITED), _event(Notice.REVIEWED), _event(Notice.DELEGATED, 2)])
    html = timeline({}, events, running=True)
    assert LABELS["step_active"][2] in html
    assert LABELS["confirmed"] not in html
    events.append(_event(Notice.AUDITED, 2))
    assert LABELS["consolidating"] in progress(events)
    assert LABELS["updated"].format(revision=2) in timeline({"revision": 2, "status": Notice.WAITING}, events)


def test_revision_visible_and_edit_escaped():
    html = summary("Parecer", "<strong>texto</strong>", revision=3)
    assert "Revisão 3" in html
    assert "<strong>" not in html


def test_navigation_names_the_task_in_each_language():
    from app.review_views import CATALOGS

    assert CATALOGS["en"]["navigation"] == "Case review"
    assert CATALOGS["pt-BR"]["navigation"] == "Revisão de casos"


@pytest.mark.parametrize("locale", ["en", "pt-BR"])
def test_open_reasons_keep_other_gaps_and_explain_missing_rate_once(locale):
    from app.review_views import CATALOGS, left_open

    labels = CATALOGS[locale]
    pending = [Reason.MISSING, Reason.SOURCE_GAP, Reason.SOURCE_GAP, Reason.INTENT]
    html = left_open(pending, labels=labels, missing_date="2026-10-20")
    assert html.count(labels["missing_body"].format(date="2026-10-20")) == 1
    assert html.count(labels["reasons"][Reason.MISSING]) == 1
    assert html.count(labels["reasons"][Reason.SOURCE_GAP]) == 1
    assert labels["reasons"][Reason.INTENT] in html
    assert labels["reasons"][Reason.MISSING] in left_open(pending, labels=labels)


@pytest.mark.parametrize(
    ("locale", "title", "language", "publication"),
    [
        ("en", "Investigation incomplete", "Portuguese", "Only verified findings are published."),
        ("pt-BR", "Investigação incompleta", "português", "Só os achados verificados são publicados."),
    ],
)
def test_incomplete_investigation_and_original_record_copy(locale, title, language, publication):
    from app.review_views import CATALOGS, published

    labels = CATALOGS[locale]
    assert labels["interrupted"] == title
    html = published("Reembolso confirmado.", [], labels=labels)
    assert language in html and publication in html and "Reembolso confirmado." in html


@pytest.mark.parametrize("locale", ["en", "pt-BR"])
def test_readable_findings_keep_citations_and_escape_free_text(locale):
    from app.review_views import CATALOGS, review_record, source_list

    refs = ["api:transaction:TX-1", "calc:gap:TX-1", "policy:terms#p"]
    answer = (
        "Valor: 10 EUR. [api:transaction:TX-1]\nTaxa: 2. [api:transaction:TX-1]\n"
        "Total: 20 BRL. [calc:gap:TX-1 api:transaction:TX-1]\nRegra\nConteúdo. [policy:terms#p]\n"
        "<script>alert(1)</script> [unknown]\nInformação pendente: referência."
    )
    html = review_record(answer, refs, labels=CATALOGS[locale])
    assert "10 EUR" in html and "20 BRL" in html and "referência" in html
    assert "<script>" not in html and "&lt;script&gt;" in html and "[unknown]" in html
    assert "api:transaction" not in html
    assert html.count('class="ll-reference"') == 4
    assert "Regra" in html and "Conteúdo" in html
    sources = source_list(refs, labels=CATALOGS[locale])
    assert all(sources.count(ref) == 1 for ref in refs)
    assert "&lt;unsafe&gt;" in source_list(["<unsafe>"], labels=CATALOGS[locale])


@pytest.mark.parametrize("locale", ["en", "pt-BR"])
def test_known_pending_reasons_are_readable_without_rewriting_unknown_lines(locale):
    from app.review_views import CATALOGS, review_record
    from ledgerlens.multiagent.locale_data import text

    label = text("missing_information", locale)
    answer = (
        f"{label}: get_reference_fx: FX_UNAVAILABLE.\n"
        f"{label}: REFUND_SOURCES_INCOMPLETE.\n"
        f"{label}: <custom>."
    )
    labels = CATALOGS[locale]
    html = review_record(answer, [], labels=labels)
    assert "FX_UNAVAILABLE" not in html and "REFUND_SOURCES_INCOMPLETE" not in html
    assert all(message in html for message in labels["pending_explanations"].values())
    assert "&lt;custom&gt;." in html
