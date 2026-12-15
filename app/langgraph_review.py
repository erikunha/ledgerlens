"""Review a synthetic payment investigation using a local Supabase database."""

import json
import os
from functools import partial
from uuid import uuid4

import psycopg
import streamlit as st
from psycopg.conninfo import conninfo_to_dict

from app.streamlit_app import REVIEW_CASE_PARAM, REVIEW_THREAD_PARAM
from app.streamlit_app import main as portal_main
from ledgerlens.multiagent.policy_backend import POLICY_DSN_ENV
from ledgerlens.multiagent.profile import bundled_resource, load_profile
from ledgerlens.multiagent.runtime_db import AUDIT_DATABASE_URL, DATABASE_URL
from ledgerlens.multiagent.service import (
    ACTIVE,
    REVIEWER,
    THREAD_ID,
    CaseMismatch,
    Conflict,
    InvestigationService,
    NotFound,
    Principal,
)
from ledgerlens.multiagent.state import COMPLETED, WITH_PENDING, Notice
from ledgerlens.multiagent.workbench import WorkbenchError, open_workbench

LOOPBACK = {"localhost", "127.0.0.1", "::1"}
DEFAULT_CASE = "EC-11"
DEMO_SUBJECT = "offline-demo"
LABELS = json.loads(bundled_resource("review_panel.json").read_text(encoding="utf-8"))
STATUS = {
    ACTIVE: LABELS["running"],
    Notice.WAITING: LABELS["waiting"],
    COMPLETED: LABELS["completed"],
    WITH_PENDING: LABELS["with_pending"],
}


def _local_database(dsn: str) -> bool:
    try:
        connection = conninfo_to_dict(dsn)
    except psycopg.Error:
        return False
    host = connection.get("host")
    return host in LOOPBACK and connection.get("hostaddr", host) in LOOPBACK


def render_review() -> None:
    st.title(LABELS["title"])
    st.caption(LABELS["caption"])
    primary = os.getenv(DATABASE_URL, "")
    connections = [primary, os.getenv(POLICY_DSN_ENV) or primary, os.getenv(AUDIT_DATABASE_URL) or primary]
    if (os.getenv("LEDGERLENS_OFFLINE") != "1" or st.get_option("server.address") not in LOOPBACK
            or not all(_local_database(dsn) for dsn in connections)):
        st.error(LABELS["local_only"])
        return

    profile = load_profile()
    case_ids = tuple(profile.cases)
    requested_case = st.query_params.get(REVIEW_CASE_PARAM)
    case_id = st.selectbox(
        LABELS["case"], case_ids, index=case_ids.index(requested_case if requested_case in case_ids else DEFAULT_CASE)
    )
    case = profile.cases[case_id]
    requested_thread = st.query_params.get(REVIEW_THREAD_PARAM, "")
    thread = requested_thread
    if requested_case not in (None, case_id) or not THREAD_ID.fullmatch(thread):
        thread = f"demo-{uuid4().hex}"
    if requested_case != case_id or requested_thread != thread:
        st.query_params.update({REVIEW_CASE_PARAM: case_id, REVIEW_THREAD_PARAM: thread})
    service = InvestigationService(None, partial(open_workbench, profile), locale=profile.language)
    actor = Principal(DEMO_SUBJECT, case.account_id, REVIEWER)
    try:
        try:
            view = service.inspect(actor, thread, case_id=case_id)
        except NotFound:
            view = None
        st.write(case.question)
        st.caption(LABELS["thread"].format(thread=thread))
        if view is None:
            if not st.button(LABELS["start"], type="primary"):
                return
        if view is None or (view["status"] == ACTIVE and st.button(LABELS["resume"], key="resume", type="primary")):
            with st.spinner(LABELS["consulting"]):
                service.start(actor, thread, case_id=case_id, case_bound=True)
            st.rerun()
        status = view["status"]
        st.subheader(STATUS.get(status, status))
        if status == Notice.WAITING:
            st.text(view["proposal"])
            st.caption(LABELS["revision"].format(revision=view["revision"], references=len(view["evidence_ids"])))
            approve, reject = st.columns(2)
            action = None
            if approve.button(LABELS["approve"], type="primary"):
                action = "approve"
            if reject.button(LABELS["reject"]):
                action = "reject"
            if action:
                service.review(actor, thread, view["interrupt_id"], view["revision"], action)
                st.rerun()
        elif view.get("result"):
            st.text(view["result"]["answer"])
            for item in view["result"].get("missing_information", []):
                st.write(item)
        if view.get("pending"):
            st.write(LABELS["pending"], ", ".join(item.replace("_", " ") for item in view["pending"]))
        events = service.events(actor, thread)
        st.dataframe([
            {LABELS["sequence"]: ev["sequence"], LABELS["revision_column"]: ev["revision"],
             LABELS["event"]: ev["event"], LABELS["origin"]: ev["origin"]}
            for ev in events
        ], hide_index=True)
        if st.button(LABELS["refresh"]):
            st.rerun()
    except CaseMismatch:
        st.warning(LABELS["case_mismatch"])
    except (Conflict, NotFound):
        st.warning(LABELS["changed"])
    except (psycopg.Error, WorkbenchError):
        st.error(LABELS["database_error"])


if __name__ == "__main__":
    portal_main(review_page=(LABELS["navigation"], render_review))
