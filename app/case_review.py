"""Review a synthetic payment investigation using a local Supabase database."""

import os
from functools import partial
from html import escape
from time import monotonic_ns
from uuid import uuid4

import psycopg
import streamlit as st
from langsmith import tracing_context
from psycopg.conninfo import conninfo_to_dict

from app.language import EN, PT, language, tr
from app.review_evidence import review_facts
from app.review_views import (
    CATALOGS,
    FINAL,
    SETTLED,
    STYLE,
    comparison,
    left_open,
    neutral,
    note,
    outcome,
    progress,
    published,
    review_record,
    reviewed,
    source_list,
    summary,
    timeline,
)
from app.streamlit_app import REVEAL_PAGE, REVIEW_CASE_PARAM, REVIEW_THREAD_PARAM
from app.streamlit_app import main as portal_main
from ledgerlens.multiagent.locale_data import text as reasoning_text
from ledgerlens.multiagent.policy_backend import POLICY_DSN_ENV, PolicyBackendError
from ledgerlens.multiagent.profile import ProfileError, load_profile
from ledgerlens.multiagent.runtime_db import AUDIT_DATABASE_URL, DATABASE_URL, RuntimeSchemaUnavailable
from ledgerlens.multiagent.service import (
    ACTIVE,
    REVIEW_EDIT,
    REVIEW_REJECT,
    REVIEWER,
    SOURCE_CHANGED,
    CaseMismatch,
    Conflict,
    InvestigationService,
    NotFound,
    Principal,
)
from ledgerlens.multiagent.state import Notice, Reason
from ledgerlens.multiagent.workbench import WorkbenchError, evidence_version, open_workbench
from ledgerlens.observability import public_trace

LOOPBACK = {"localhost", "127.0.0.1", "::1"}
DEFAULT_CASE = "EC-11"
DEMO_SUBJECT = "offline-demo"
VISITOR = "review_visitor"
APPROVE = "approve"
PICK = "review_choice"
# The investigation being reviewed, as (case id, thread). It lives only in this server session, on purpose:
# a reload opens a new session and runs the selected case again, so no review state survives it, and the
# address never names a thread.
THREAD_KEY = "review_thread"
FAILURE = "review_failure"
UNCONFIRMED = "review_unconfirmed"
BUSY = "thread_ocupada"
STARTED = "review_started"
REVEAL_NEW_REVIEW = "reveal_new_review"
EDIT_LIMIT = 8000


def _local_database(dsn: str) -> bool:
    try:
        connection = conninfo_to_dict(dsn)
    except psycopg.Error:
        return False
    host = connection.get("host")
    return host in LOOPBACK and connection.get("hostaddr", host) in LOOPBACK


def _new_thread():
    st.session_state.pop(PICK, None)
    st.session_state.pop(THREAD_KEY, None)
    st.session_state[REVEAL_NEW_REVIEW] = True


def _new_button():
    labels = CATALOGS[language()]
    st.button(labels["new_review"], key="new_review", on_click=_new_thread)


def _choose(choice=None):
    st.session_state[PICK] = choice


def _identity(view):
    return view["run_id"], view.get("interrupt_id"), view.get("revision")


def _references(view):
    # The audit sorts IDs, while publication follows the investigator's evidence order.
    refs = view.get("evidence_ids") or [e["id"] for e in (view.get("result") or {}).get("evidence", [])]
    return sorted(set(refs))


def _refund_preview(view, facts) -> bool:
    # A new audit or a disputed fact can exclude claims from the released answer.
    return (
        bool(facts)
        and bool(facts["missing_rate"])
        and view["revision"] == 1
        and Reason.SOURCE_GAP in view["pending"]
        and set(view["pending"]) <= {Reason.SOURCE_GAP, Reason.INTENT}
    )


def _decision(view, *, facts=None):
    """Bind confirmation to the exact interruption the reviewer saw, across Streamlit reruns."""
    labels = CATALOGS[language()]
    identity = _identity(view)
    choice = st.session_state.get(PICK)
    if choice and choice[0] != identity:
        _choose()
        st.warning(labels["changed"])
        return
    missing_audit = Reason.UNAVAILABLE in view["pending"]
    if not choice:
        text = labels["unavailable_info" if missing_audit else "decision_info"]
        st.html(f'<div class="ll-case"><strong>{labels["decision"]}</strong><p>{text}</p></div>')
        with st.container(horizontal=True, gap="small"):
            for action in (APPROVE, REVIEW_REJECT, REVIEW_EDIT):
                label = "approve_empty" if action == APPROVE and missing_audit else action
                primary = action == APPROVE and not missing_audit
                st.button(
                    labels[label],
                    key=action,
                    type="primary" if primary else "secondary",
                    on_click=_choose,
                    args=((identity, action),),
                )
        st.caption(labels["no_money"])
        return

    action = choice[1]
    key = f"confirm_{action}"
    message = "unavailable_info" if missing_audit and action == APPROVE else f"{action}_info"
    if action == APPROVE and facts is not None and _refund_preview(view, facts):
        st.html(neutral(labels["verified_refund"], labels["summary"].format(**facts)))
        st.html(note(labels["missing_title"], labels["missing_body"].format(date=facts["refunded_on"])))
    else:
        st.html(note(labels[key], labels[message]))
    edited = None
    if action == REVIEW_EDIT:
        if language() == EN:
            st.caption("The auditor checks edits against the original Portuguese evidence.")
        edited = st.text_area(
            labels["edited_text"],
            value=view["proposal"],
            key="edited_text",
            height=300,
            max_chars=EDIT_LIMIT,
        )
    validation = st.empty() if action == REVIEW_EDIT else None
    with st.container(horizontal=True, gap="small"):
        st.button(labels["cancel"], key="cancel", on_click=_choose)
        if st.button(labels[key], key=key, type="secondary" if action == REVIEW_REJECT else "primary"):
            if edited is not None and (not edited.strip() or edited.strip() == view["proposal"].strip()):
                validation.warning(labels["edit_required" if edited.strip() else "edit_empty"])
                return
            return action, edited


def _review_content(view, events, facts, *, heading=st, preview=False):
    labels = CATALOGS[language()]
    result = view.get("result") or {}
    answer = view.get("proposal") or result.get("answer")
    status = outcome(view, events)
    settled = status in SETTLED
    body = labels.get(f"{status}_info", "")
    if facts and not body and not preview:
        body = labels["summary"].format(**facts)
    title = labels["rejected_none"] if status == "rejected" else labels[status]
    heading.html(summary(title, body, revision=view.get("revision"), labels=labels))
    if status == "rejected":
        return
    if facts:
        # A decided review no longer asks the reviewer to explain the gap: the open part is listed below.
        st.html(comparison(facts, labels=labels, notes=not settled and not preview))
    if settled and answer:
        refs = _references(view)
        st.html(published(answer, refs, labels=labels))
    elif answer and not facts:
        # Claims are plain text. Never interpret an operator's edit as HTML or Markdown.
        claims = result.get("claims", [])
        if claims:
            claim = claims[-1]["text"]
            ids = claim.partition(":")[0]
            if claim == reasoning_text("comparison_fact", PT, ids=ids):
                claim = reasoning_text("comparison_fact", language(), ids=ids)
            st.html(f'<div class="ll-case"><p>{escape(claim)}</p></div>')
        elif view.get("revision") == 1:
            st.html(summary(labels["details"], answer.splitlines()[0]))
    if view.get("proposal") and view["revision"] > 1:
        st.caption(labels["edited_notice"].format(revision=view["revision"]))
        st.html(f'<div class="ll-case"><p style="white-space:pre-wrap">{escape(answer)}</p></div>')
    pending = view.get("pending", [])
    if settled:
        if pending:
            missing_date = facts["refunded_on"] if facts and facts["missing_rate"] else None
            st.html(left_open(pending, labels=labels, missing_date=missing_date))
        return
    if view.get("proposal") and view["revision"] > 1:
        messages = " ".join(labels["reasons"].get(code, code) for code in pending)
        if pending:
            st.html(note(labels["reaudit"], messages))
        else:
            st.html(neutral(labels["reaudit"], labels["reaudit_clean"]))
    elif pending:
        # The missing quote explains both the evidence gap and the unanswered question.
        if _refund_preview(view, facts):
            return
        if facts and facts["missing_rate"]:
            pending = [code for code in pending if code != Reason.SOURCE_GAP]
        if pending:
            messages = [labels["reasons"].get(code, code) for code in pending]
            st.html(note(labels["pending"], " ".join(messages)))


def _details(view, events, thread, refs, *, record=True):
    labels = CATALOGS[language()]
    answer = view.get("proposal") or (view.get("result") or {}).get("answer")
    if answer:
        # A published answer is already shown in full above, so the record is not repeated beside it.
        if record:
            with st.expander(labels["details"], expanded=True):
                if language() == EN:
                    st.caption(labels["original_record"])
                st.html(review_record(answer, refs, labels=labels))
                if st.toggle(labels["original"], key=f"original-{thread}-{view['revision']}"):
                    st.text(answer)
        if refs:
            with st.expander(labels["sources"], expanded=True):
                count = labels["single_source"] if len(refs) == 1 else labels["source_count"]
                st.caption(count.format(revision=view["revision"], references=len(refs)))
                st.html(source_list(refs, labels=labels))
    with st.expander(labels["flow_events"], expanded=True):
        st.caption(labels["thread"].format(thread=thread))
        st.dataframe(
            [
                {
                    labels["sequence"]: ev["sequence"],
                    labels["revision_column"]: ev["revision"],
                    labels["event"]: labels["notice_labels"].get(ev["event"], ev["event"]),
                    labels["origin"]: ev["origin"],
                }
                for ev in events
            ],
            hide_index=True,
        )
    st.button(labels["refresh"], key="refresh")


def _case_header(profile):
    labels = CATALOGS[language()]
    requested = st.query_params.get(REVIEW_CASE_PARAM)
    cases = tuple(profile.cases)
    with st.container(key="review-top"):
        title, select = st.columns([5, 1], vertical_alignment="center")
        with select:
            case_id = st.selectbox(
                labels["case"],
                cases,
                index=cases.index(requested if requested in cases else DEFAULT_CASE),
                label_visibility="collapsed",
            )
        with title:
            st.title(labels["title"])
            question = labels.get("questions", {}).get(case_id, profile.cases[case_id].question)
            st.html(f'<div class="ll-question">{escape(question)}</div>')
    # Links made before the thread left the address still carry it. Ignore it and clear it from the bar.
    if REVIEW_THREAD_PARAM in st.query_params:
        del st.query_params[REVIEW_THREAD_PARAM]
    held = st.session_state.get(THREAD_KEY)
    if not held or held[0] != case_id:
        st.session_state[THREAD_KEY] = case_id, f"demo-{uuid4().hex}"
        _choose()
    thread = st.session_state[THREAD_KEY][1]
    if requested != case_id:
        st.query_params[REVIEW_CASE_PARAM] = case_id
    return case_id, thread


def _investigation(profile, case_id, thread, rail, subject, heading, *, public=False):
    labels = CATALOGS[language()]
    service = InvestigationService(None, partial(open_workbench, profile), locale=profile.language)
    actor = Principal(subject, profile.cases[case_id].account_id, REVIEWER)
    try:
        view = service.inspect(actor, thread, case_id=case_id)
    except NotFound:
        view = {}
    events = service.events(actor, thread, run_id=view["run_id"]) if view else []
    rail.html(timeline(view, events, labels=labels))
    receipts = st.session_state.setdefault(UNCONFIRMED, {})
    pending = receipts.get(thread)
    if pending and (not view or pending[0] != _identity(view)):
        receipts.pop(thread)
        pending = None

    def update(event):
        events.append(event)
        rail.html(timeline(view, events, running=True, labels=labels))
        heading.html(progress(events, labels=labels))

    def execute(operation, *args, **kwargs):
        if not public:
            return operation(*args, **kwargs, on_event=update)
        initial_count = len(events)
        started_at = monotonic_ns()
        result = None
        try:
            with tracing_context(enabled=False, parent=False):
                result = operation(*args, **kwargs, on_event=update)
        finally:
            public_trace.queue_review(
                succeeded=result is not None,
                duration_ms=(monotonic_ns() - started_at) // 1_000_000,
                event_count=len(events) - initial_count,
                waiting_for_review=result is not None and result.get("status") == Notice.WAITING,
            )

    status = view.get("status")
    if not view:
        _review_content(view, events, None, heading=heading)
        # A thread with no persisted state is a case the reviewer just opened or switched to. It runs once. The
        # session mark stops the rerun that follows from starting it again if the store still shows nothing.
        started = st.session_state.setdefault(STARTED, set())
        if (case_id, thread) not in started:
            started.add((case_id, thread))
            heading.html(summary(labels["running"]))
            rail.html(timeline(view, events, running=True, labels=labels))
            with st.spinner(labels["consulting"]):
                execute(service.start, actor, thread, case_id=case_id, case_bound=True)
            st.rerun()
        return
    if status == ACTIVE:
        # A run that stopped midway is resumed on request: another client may still be running it.
        _review_content(view, events, None, heading=heading)
        if st.button(labels["resume"], key="resume", type="primary"):
            heading.html(summary(labels["running"]))
            rail.html(timeline(view, events, running=True, labels=labels))
            with st.spinner(labels["consulting"]):
                execute(service.start, actor, thread, case_id=case_id, case_bound=True)
            st.rerun()
        _details(view, events, thread, [])
        return

    refs = _references(view)
    if refs or status == Notice.WAITING:
        version = evidence_version(profile, actor.account_id, case_id)
        recorded = service.review_context(actor, thread, view, version)
        if recorded:
            pending = _identity(view), recorded
    facts = review_facts(profile, case_id, refs, language=language()) if refs else None
    waiting = status == Notice.WAITING
    awaiting_receipt = waiting and reviewed(view, events)
    can_decide = waiting and bool(view.get("interrupt_id")) and not pending and not awaiting_receipt
    preview = can_decide and st.session_state.get(PICK) == (_identity(view), APPROVE) and _refund_preview(view, facts)
    _review_content(view, events, facts, heading=heading, preview=preview)
    action = None
    if pending:
        st.warning(labels["pending_receipt"] + ". " + labels["pending_help"])
        st.button(labels["receipt"], key="receipt")
        if st.button(labels["retry_decision"], key="retry_decision"):
            action = pending[1]
    elif awaiting_receipt:
        st.info(labels["awaiting_receipt"])
    elif can_decide:
        action = _decision(view, facts=facts)
    elif status in FINAL:
        _choose()
        _new_button()
    if action:
        _choose()
        receipts[thread] = _identity(view), action
        heading.html(summary(labels["review_again" if action[0] == REVIEW_EDIT else "saving"]))
        with st.spinner(labels["review_again" if action[0] == REVIEW_EDIT else "saving"]):
            execute(service.review, actor, thread, view["interrupt_id"], view["revision"], *action)
        receipts.pop(thread, None)
        st.rerun()
    _details(view, events, thread, refs, record=outcome(view, events) not in SETTLED)


def _space_database(primary, connections):
    # Use the same verified pooler, project and server role as the Space startup check.
    if not primary or any(connection != primary for connection in connections):
        return False
    try:
        from scripts.check_space_database import _database_url

        validated, _ = _database_url()
        return validated == primary
    except (ImportError, ValueError, psycopg.Error):
        return False


def render_review(*, public=False) -> None:
    labels = CATALOGS[language()]
    st.html(STYLE)
    primary = os.getenv(DATABASE_URL, "")
    connections = [primary, os.getenv(POLICY_DSN_ENV) or primary, os.getenv(AUDIT_DATABASE_URL) or primary]
    local = (
        (os.getenv("LEDGERLENS_OFFLINE") == "1" or (not public and os.getenv("LEDGERLENS_LOCAL_REVIEW") == "1"))
        and st.get_option("server.address") in LOOPBACK
        and all(_local_database(dsn) for dsn in connections)
    )
    permitted = local or (public and _space_database(primary, connections))
    subject = DEMO_SUBJECT
    if public:
        # The URL selects a conversation only within this browser's server-side session.
        subject = st.session_state.setdefault(VISITOR, uuid4().hex)
        st.caption(
            tr(
                "Synthetic data. Reloading starts a new session. Keep personal data out of your edits.",
                "Dados fictícios. Recarregar inicia outra sessão. Evite incluir dados pessoais ao editar.",
            )
        )
    try:
        profile = load_profile() if permitted else None
    except ProfileError:
        profile = None
    if profile:
        case_id, thread = _case_header(profile)
    else:
        st.title(labels["title"])
    with st.container(key="case-state"):
        heading = st.empty()
    with st.container(key="review-body"):
        agents, right = st.columns([1, 2], gap="large")
        with agents, st.container(key="review-rail"):
            rail = st.empty()
            rail.html(timeline({}, [], blocked=not profile, labels=labels))
        with right, st.container(key="review-verdict"):
            if not profile:
                if public:
                    st.error(
                        tr(
                            "Review is unavailable. Check the server configuration.",
                            "Revisão indisponível. Confira a configuração do servidor.",
                        )
                    )
                    return
                st.html(summary(labels["local_title" if not local else "source_change"]))
                st.error(labels["local_only" if not local else "source_help"])
                return
            failure = st.session_state.pop(FAILURE, None)
            if failure and failure[0] == thread:
                rail.html(timeline({}, [], blocked=True, labels=labels))
                _failure(thread, failure[1])
                _reveal_new_review()
                return
            try:
                _investigation(profile, case_id, thread, rail, subject, heading, public=public)
            except (
                CaseMismatch,
                Conflict,
                NotFound,
                psycopg.Error,
                RuntimeSchemaUnavailable,
                WorkbenchError,
                PolicyBackendError,
                ConnectionError,
                TimeoutError,
            ) as exc:
                _choose()
                # A retry after a failed start must run the case again.
                st.session_state.get(STARTED, set()).discard((case_id, thread))
                # A clean render removes every confirmation widget from the failed attempt.
                st.session_state[FAILURE] = thread, _failure_kind(exc)
                st.rerun()
            _reveal_new_review()


def _reveal_new_review():
    # The first run starts the investigation and reruns before the verdict is ready.
    if st.session_state.pop(REVEAL_NEW_REVIEW, False):
        st.html(REVEAL_PAGE, unsafe_allow_javascript=True)


def _failure_kind(exc):
    if isinstance(exc, CaseMismatch):
        return "mismatch_title"
    if isinstance(exc, Conflict) and str(exc) == BUSY:
        return "busy"
    if isinstance(exc, (Conflict, NotFound)):
        return "source_change" if str(exc) == SOURCE_CHANGED else "changed_title"
    return "read_error"


def _failure(thread, kind):
    labels = CATALOGS[language()]
    receipts = st.session_state.get(UNCONFIRMED, {})
    if kind == "mismatch_title":
        st.html(summary(labels["mismatch_title"]))
        st.warning(labels["case_mismatch"])
        _new_button()
    elif kind == "busy":
        st.warning(labels["busy"])
        st.button(labels["view_latest"], key="view_latest")
    elif kind in {"source_change", "changed_title"}:
        receipts.pop(thread, None)
        changed = kind == "source_change"
        st.warning(labels["source_change" if changed else "changed_title"])
        if changed:
            st.caption(labels["source_help"])
            _new_button()
        else:
            st.button(labels["view_latest"], key="view_latest")
    elif thread in receipts:
        st.html(summary(labels["unknown"], labels["unknown_help"]))
        st.button(labels["receipt"], key="check_receipt")
    else:
        st.html(summary(labels["read_error"]))
        st.error(
            tr("Could not load the investigation from Supabase.", "Não foi possível ler a investigação no Supabase.")
        )
        st.button(labels["retry"], key="retry")


if __name__ == "__main__":
    portal_main(review_page=(CATALOGS[language()]["navigation"], render_review))
