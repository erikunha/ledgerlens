"""LedgerLens Pay presents an editable, scripted investigation alongside the selected account.

Start with the featured payment or choose a statement entry. Both actions prepare a question that the visitor
can edit before sending. Customers and merchants see their own activity, refunds, disputes and applicable payouts.

What the agent gets: the question, and a context message with the signed-in account and the line picked. Its tools
and the verifier read a copy of the ledger that holds only that account's records (`scoped_ledger`), so a query
cannot reach another customer's rows.

The conversation lives in `session_state` with one `thread_id` per account; switching account starts a new one.
The question shows up right away, before the investigation. While the agent works, the assistant's message shows the
investigation's trace in an `st.status`, like LangSmith's run tree: the root `investigate`, triage (prompt, model,
parser), the agent with each model call (name, tokens) and each tool (arguments, the response envelope and the
generated SQL), the plan's single follow-up, verification with one node per claim (check, label, NLI scores) and
escalation. Each node shows `run_type · name · latency · tokens` and opens the span's JSON; an error shows in red. At
the end the expanded block shows a summary ("Checked 4 sources in 6.2 s: 3 claims supported, 1 without
evidence"), the answer appears below it, and the spans are kept with the message, so the trace can still be opened
in the history. Opt-in public telemetry sends only operational metrics. The local
spans come from `investigate(..., on_event=...)` (`ledgerlens.observability.trace`); the tools run in the graph's
threads, so the investigation runs in a thread of its own and the page draws the spans that arrive on a queue. The
answer does not stream token by token: the verifier reads the whole answer and may rewrite it (an unavailable rate
gets named), so it appears finished, after verification. `st.chat_input` takes no initial value, so the question box
uses `st.text_input` with an explicit Send button.

The switch "Show the agent trace" (off by default) shows the trace on each answer, the evidence citations in the text
and the ledger records the agent read, and marks the lines read on the statement. With it off, the answer shows with
no trace and no citations, as a support reply would, and the trace stays stored with the message.

Payments offers scripted answers and visitor-funded OpenAI investigations in the same account conversation.
Run: `uv run uvicorn app.server:portal --port 8501`.
"""

from __future__ import annotations

import logging
import queue
import re
import tempfile
import threading
import uuid
from collections.abc import Callable
from functools import partial
from hashlib import sha256
from os import environ
from pathlib import Path
from time import monotonic_ns
from typing import Any

import psycopg
import streamlit as st
from langsmith import tracing_context

from app.investigation_copy import (
    account_label,
    display_english_answer,
    display_label,
    display_question,
    display_trace_summary,
    display_value,
    line_title,
    translated_answer,
)
from app.language import is_pt, language, language_selector, localized_key, localized_tabs, tr
from ledgerlens import demo
from ledgerlens.agents.integrator import Integrator, build_integrator, investigate
from ledgerlens.api.accounts import Account, account_statement, load_account_profile, load_accounts, scoped_ledger
from ledgerlens.classic_store import DATABASE_ENV
from ledgerlens.config import ConfigError, offline
from ledgerlens.embeddings import OfflineEmbeddings
from ledgerlens.eval.dataset import build_sample_ledger
from ledgerlens.memory.long_term import CaseMemory
from ledgerlens.observability.public_trace import queue_investigation
from ledgerlens.observability.trace import Span
from ledgerlens.offline import ScriptedChatModel, text_message
from ledgerlens.prompts.ai_disclosure import AI_DISCLOSURE
from ledgerlens.schemas import InvestigationResult
from ledgerlens.tools.fx import FxClient
from ledgerlens.verify import verify_result
from ledgerlens.verify.nli import StubNli

log = logging.getLogger(__name__)

BRAND = "LedgerLens Pay"
SCRIPTED_MODE = "Scripted demo"
OPENAI_MODE = "OpenAI"
DEFAULT_ACCOUNT = "C-0412"
PAGE_SIZE = 10
CHAT_HEIGHT = 420
LIVE_POLL_SECONDS = 2
NANOSECONDS_PER_MILLISECOND = 1_000_000
TOOL_RUN_TYPE = "tool"
INVESTIGATION_ERROR = "error"
USER_AVATAR = ":material/person:"
ASSISTANT_AVATAR = ":material/support_agent:"
WORKING = "Checking your account"
# the icon of each state of a trace span
SPAN_ICONS = {
    "running": ":gray[:material/hourglass_top:]",
    "ok": ":green[:material/check_circle:]",
    "error": ":red[:material/error:]",
}
VERDICT_COLORS = {"supported": "green", "contradicted": "red", "not_enough_evidence": "orange"}
# what Streamlit's Markdown would read as formatting: emphasis, code, link and quote, math, HTML, table
MARKDOWN_SPECIAL = re.compile(r"([\\`*_\[\]$<>~|])")
TEST_MESSAGES = {"teste", "test", "testing", "hello", "hi", "oi", "olá", "ola"}
SCOPE_REPLY = "I received your message. Ask about a payment, refund, dispute or payout, or choose a sample question."
OFFLINE_REFUSAL = "I can only answer the suggested questions in this offline payments demo."
PAYMENTS_MODE = (
    "Try a suggested question for a scripted answer, or connect your OpenAI key to investigate a published case."
)
OFFLINE_ASK_HELP = "This offline demo has scripted answers for some lines only. Try a suggested question."
TABS = {"activity": None, "refunds": "Refund", "disputes": "Chargeback", "payouts": "Payout"}
CITATION = re.compile(r"\s*\[((?:sql|api|policy|fx|calc|case):[^\]]*)\]")
STYLE = """
<style>
/* Hide the previous result while Streamlit switches cases or accounts. */
.block-container:has(.st-key-review-top, .st-key-brand) .stElementContainer[data-stale="true"]:not(
  [data-retained], .st-key-demo-navigation *, :has(input, textarea, select, .stSpinner, .stCacheSpinner, .stProgress)) {
  display: none;
}
/* A catalog change can leave the old scenario picker beside the current one. */
.block-container:has(.st-key-recording_kind, .st-key-proof_recording) .stElementContainer[data-stale="true"]:not(
  [data-retained], .st-key-demo-navigation *, :has(h1, .stSpinner, .stCacheSpinner, .stProgress)) {
  display: none;
}
/* An expander title sits outside the elements that Streamlit marks as stale. */
.block-container:has(.st-key-recording_kind, .st-key-proof_recording)
  [data-testid="stExpander"]:has(.stElementContainer):not([data-retained], :has(
  .stElementContainer:not([data-stale="true"]), [data-retained], .stSpinner, .stCacheSpinner, .stProgress)) {
  display: none;
}
.st-key-simulator-decision .stElementContainer[data-stale="true"]:not([data-retained]) {
  display: none;
}
/* Streamlit puts the trace summary outside its stale detail elements. */
.st-key-chat .stChatMessage:has(.stElementContainer[data-stale="true"]:not([data-retained])) {
  display: none;
}
.st-key-demo-navigation [data-testid="stElementContainer"]:has([data-testid="stLinkButton"]) {
  margin-inline-start: auto;
}
header[data-testid="stHeader"], [data-testid="stMainMenu"], [data-testid="stStatusWidget"],
[data-testid="stHeadingActionElements"], [data-testid="stSidebarCollapsedControl"],
[data-testid="InputInstructions"] { display: none !important; }
.st-key-answer-mode, .st-key-paid-answer-mode { position: sticky; top: 0; z-index: 8; padding: .45rem .8rem;
  background: var(--st-background-color); border: 1px solid #d5e1f0; border-radius: .6rem; color: #294568; }
.st-key-paid-answer-mode { background: #fff1c7; color: #533205; border: 2px solid #a66508; }
.st-key-paid-answer-mode button { background: #fffafa; color: #533205; }
.block-container { padding-top: 1.1rem; max-width: 1250px; }
.st-key-demo-navigation { padding-bottom: .75rem; border-bottom: 1px solid #dbe2ec; row-gap: .4rem; }
.ll-wordmark { display: inline-flex; align-items: center; gap: .55rem; margin-right: .75rem;
  color: #162a49; font-size: 1.15rem; font-weight: 750; letter-spacing: -.04em; }
.ll-wordmark span { position: relative; width: 1.55rem; height: 1.55rem; border-radius: .42rem; background: #2f5bd3; }
.ll-wordmark span::before, .ll-wordmark span::after { content: ""; position: absolute; left: .34rem;
  height: 2px; border-radius: 2px; background: white; }
.ll-wordmark span::before { top: .42rem; width: .85rem; box-shadow: 0 .31rem white; }
.ll-wordmark span::after { top: 1.04rem; width: .5rem; }
.st-key-demo-navigation button p, .st-key-demo-navigation a p { font-size: .91rem; }
.block-container [data-testid="stHeading"] :is(h1,h2,h3) { letter-spacing: -.025em; line-height: 1.25;
  color: #182c48; padding: .2rem 0; }
.block-container [data-testid="stHeading"] h1 { font-size: 1.8rem; }
.block-container [data-testid="stHeading"] h2 { font-size: 1.38rem; }
.block-container [data-testid="stHeading"] h3 { font-size: 1.15rem; }
.block-container [data-testid="stMetricLabel"] p { white-space: normal; overflow-wrap: anywhere; }
.block-container [data-testid="stMetricValue"] { font-variant-numeric: tabular-nums; font-size: 1.65rem; }
.block-container [data-testid="stExpander"] [data-testid="stJson"] { max-height: 16rem; overflow: auto; }
.block-container [data-testid="stExpander"] summary { min-height: 2.75rem; }
.block-container [data-testid="stExpander"] summary p { line-height: 1.45; font-weight: 600; }
.block-container [data-testid="stExpander"] details[open] > summary { border-bottom: 1px solid #dde4ef; }
.block-container [class*="st-key-change-values-"] [data-testid="stMetricValue"] { font-size: 1.05rem; }
.block-container [data-testid="stMetricValue"] > div { white-space: normal; overflow-wrap: anywhere; }
.block-container [class*="st-key-line-"] [data-testid="stCaptionContainer"] p { font-size: .9rem; color: #49596f; }
.block-container :is(a,button):focus-visible { outline: 3px solid #3060cd; outline-offset: 2px; }
.st-key-composer, .st-key-examples { gap: .6rem; }
.st-key-examples [class*="st-key-suggestion-"] button { justify-content: flex-start; text-align: left; }
.st-key-examples [class*="st-key-suggestion-"] button p { text-align: left; }
@media (max-width: 1199px) {
  .st-key-demo-navigation { column-gap: .25rem; }
  .st-key-demo-navigation [data-testid="stElementContainer"]:has(.ll-wordmark) { flex: 1 0 calc(100% - 220px); }
  .st-key-demo-navigation [data-testid="stElementContainer"]:has([data-testid="stButton"]) {
    order: 2; flex: 1 1 15%; }
  .st-key-demo-navigation [data-testid="stButton"] button { width: 100%; }
}
@media (max-width: 900px) {
  .st-key-demo-navigation [data-testid="stElementContainer"]:has([data-testid="stButton"]) {
    flex: 1 1 30%; }
}
@media (max-width: 640px) {
  .block-container { padding: .8rem 1rem 3rem; }
  /* Streamlit's virtualized options carry aria-setsize and require a fixed row height. */
  [data-testid="stSelectboxVirtualDropdown"] [role="option"]:not([aria-setsize]) {
    height: auto; min-height: 2.5rem;
  }
  [data-testid="stSelectboxVirtualDropdown"] [role="option"]:not([aria-setsize]) [data-item-hl] {
    height: auto; white-space: normal; overflow-wrap: anywhere; padding-block: .4rem;
  }
  .st-key-demo-navigation [data-testid="stElementContainer"]:has([data-testid="stButton"]) {
    flex: 1 1 45%; }
  .st-key-demo-navigation [data-testid="stElementContainer"]:has(.ll-wordmark) { flex: 1 0 auto; }
  .st-key-answer-mode { position: static; gap: .3rem; }
  .ll-wordmark { font-size: 1rem; margin: 0; }
}
[data-testid="stCaptionContainer"] { opacity: 1; }
[data-testid="stCaptionContainer"] p { color: #52627a; }
.st-key-brand h1 { font-size: 1.75rem; padding: 0; }
.st-key-featured-case { padding: 1rem; background: #eef4ff; border-left: 4px solid #2f5bd3; }
.block-container .st-key-featured-case [data-testid="stHeading"] h3 { max-width: 62ch; font-size: 1.3rem; }
.st-key-featured-case, .st-key-help, .st-key-brand { gap: .55rem; }
.st-key-account-card { background: var(--secondary-background-color); }
.st-key-account-card [data-testid="stMetricValue"] { font-size: 1.18rem; }
.st-key-account-card [data-testid="stMetricValue"] > div { white-space: normal; overflow-wrap: anywhere; }
.st-key-account-card [data-testid="stMetricLabel"] p { white-space: normal; overflow-wrap: anywhere; }
.ll-avatar { width: 2.6rem; height: 2.6rem; border-radius: 50%; background: #2f5bd3; color: #fff;
  display: flex; align-items: center; justify-content: center; font-weight: 600; letter-spacing: 0.02em; }
.st-key-help h3 { font-size: 1.2rem; font-weight: 600; padding-top: 0; }
.st-key-help [data-testid="stChatMessage"] p { font-size: 0.95rem; }
[class*="st-key-line-"] details summary p { font-size: 0.95rem; }
.st-key-chat [data-testid="stExpander"] [data-testid="stVerticalBlock"] { gap: 0.15rem; }
@media (min-width: 641px) {
  [data-testid="stLayoutWrapper"]:has(> .st-key-chat) {
    height: max(420px, calc(100vh - 430px)) !important; flex: 0 0 auto !important;
  }
  .st-key-chat { height: 100% !important; }
}
@media (max-width: 640px) {
  .st-key-account-card [data-testid="stHorizontalBlock"] { flex-direction: row !important; flex-wrap: wrap; }
  .st-key-account-card [data-testid="stColumn"] { min-width: 30% !important; flex: 1 1 30% !important; }
  .st-key-chat { height: auto !important; max-height: none !important; }
}
@media (max-width: 355px) {
  .ll-wordmark span { display: none; }
  .st-key-demo-navigation a [data-testid="stIconMaterial"] { display: none; }
  .st-key-demo-navigation :is(button,a) { padding-inline: .4rem; }
}
</style>
"""
# After "Ask about this": bring the question box into view, put the cursor in it and flash it once.
FOCUS_DRAFT = """
<style>
@keyframes ll-flash { 0% { box-shadow: 0 0 0 3px rgba(47, 91, 211, 0.55); } 100% { box-shadow: 0 0 0 0 transparent; } }
@media (prefers-reduced-motion: no-preference) {
  .st-key-draft textarea { animation: ll-flash 1.6s ease-out; }
}
</style>
<script>
setTimeout(() => {
  const box = document.querySelector('.st-key-draft textarea');
  if (box) {
    const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    box.scrollIntoView({block: 'nearest', behavior: reduced ? 'instant' : 'smooth'});
    box.focus({preventScroll: true});
  }
}, 250);
</script>
"""


REVEAL_PAGE = """
<script>
requestAnimationFrame(() => {
  document.querySelector('[data-testid="stMain"]')?.scrollTo({top: 0, behavior: 'instant'});
});
</script>
"""


# Scroll once after a reply, including when the last live poll finishes below the fold.
REVEAL_REPLY = """
<script>
requestAnimationFrame(() => {
  const replies = document.querySelectorAll('.st-key-chat [data-testid="stChatMessage"]');
  replies[replies.length - 1]?.scrollIntoView({block: 'nearest'});
});
</script>
"""


# ---- data ------------------------------------------------------------------------------------------------


def sample_ledger() -> Path:
    """Return the sample ledger reference for the current PostgreSQL destination."""
    # Give Streamlit a cache key that does not contain the connection string.
    database_key = sha256(environ.get(DATABASE_ENV, "").encode()).hexdigest()
    return _cached_sample_ledger(database_key)


@st.cache_resource
def _cached_sample_ledger(database_key: str) -> Path:
    path = Path(tempfile.mkdtemp(prefix="ledgerlens_app_")) / "ledger.ref.json"
    return build_sample_ledger(path)


def account_ledger(account_id: str) -> Path:
    """The copy of the ledger that holds only the account's records: what the agent's tools read."""
    return _cached_account_ledger(str(sample_ledger()), account_id)


@st.cache_resource
def _cached_account_ledger(sample_ref: str, account_id: str) -> Path:
    folder = Path(tempfile.mkdtemp(prefix=f"ledgerlens_{account_id}_"))
    return scoped_ledger(sample_ref, account_id, folder / "ledger.ref.json")


def portal_accounts() -> list[Account]:
    """The accounts offered at sign-in: the customers and merchants of the planted cases."""
    return _cached_portal_accounts(str(sample_ledger()))


@st.cache_resource
def _cached_portal_accounts(sample_ref: str) -> list[Account]:
    reserved = demo.load_manifest()["reserved_ids"]
    return load_accounts(sample_ref, [*reserved["customers"], *reserved["merchants"]])


# ---- the agent -----------------------------------------------------------------------------------------


def offline_session(account_id: str, previous: dict[str, Any] | None) -> dict[str, Any]:
    """The account's offline agent with its scripted models (agent, SQL and triage), which start with no script."""
    model, query_model, triage_model = (ScriptedChatModel(script=[]) for _ in range(3))
    ledger = account_ledger(account_id)
    embeddings = OfflineEmbeddings()
    # Each script cites sources starting at 1. Renew the tools and preserve the account conversation.
    if previous:
        memory_dir = previous["memory_dir"]
        memory = previous["agent"].case_memory
        checkpointer = previous["agent"].graph.checkpointer
    else:
        memory_dir = tempfile.TemporaryDirectory(prefix="ledgerlens_payments_memory_")
        memory = CaseMemory(memory_dir.name, embeddings=embeddings)
        checkpointer = None
    agent = build_integrator(
        model,
        db_path=ledger,
        embeddings=embeddings,
        case_memory=memory,
        checkpointer=checkpointer,
        verifier=partial(verify_result, nli=StubNli(), ledger_db=ledger),
        policy_model=ScriptedChatModel(script=[]),
        query_model=query_model,
        triage_model=triage_model,
        fx_client=FxClient(mode="fixtures", sleep=lambda _: None),
    )
    # The session owns the temporary directory for as long as its agent can recall cases.
    return {
        "agent": agent,
        "model": model,
        "query_model": query_model,
        "triage_model": triage_model,
        "memory_dir": memory_dir,
    }


def prepare_offline_turn(session: dict[str, Any], question: str, account_id: str) -> None:
    """Adds the turn's script: the planted question's, or the refusal for a question with no script.

    Triage gets its scripted answer too, so the offline trace shows the intent and the plan."""
    manifest = demo.load_manifest()
    # Questions copied from another account get the same refusal as any unscripted question.
    if not demo.question_available(question, account_id, manifest):
        question = ""
    session["triage_model"].script.append(demo.offline_triage(question, manifest))
    script = demo.offline_script(question, manifest)
    if script is None:
        session["model"].script.append(text_message(OFFLINE_REFUSAL))
        return
    messages, sqls = script
    session["model"].script.extend(messages)
    session["query_model"].script.extend(sqls)


def ask_agent(question: str, account_id: str) -> Integrator:
    """Prepare the scripted investigation for this account, preserving an explicitly injected agent."""
    if "agent" in st.session_state:
        return st.session_state["agent"]
    agents = st.session_state.setdefault("agents", {})
    session = agents[account_id] = offline_session(account_id, agents.get(account_id))
    prepare_offline_turn(session, question, account_id)
    return session["agent"]


# ---- callbacks -----------------------------------------------------------------------------------------


SELECTED_DRAFT = "selected_draft"
SCRIPTED_QUESTION = "scripted_question"


def fill_draft(text: str, selected: list[str]) -> None:
    """Puts the question in the box, without sending: the person reads, edits and sends."""
    draft = display_question(text)
    st.session_state["draft"] = draft
    st.session_state[SCRIPTED_QUESTION] = text
    st.session_state["selected"] = selected
    st.session_state[SELECTED_DRAFT] = draft.strip()
    st.session_state["focus_draft"] = True


def show_all(tab: str) -> None:
    st.session_state[f"all-{tab}"] = True


def request_openai() -> None:
    """Reuse accepted settings or open the setup drawer without changing the active mode."""
    if st.session_state.get("credential") and st.session_state.get("live_settings"):
        st.session_state["requested_answer_mode"] = OPENAI_MODE
    else:
        st.session_state["configure_requested"] = True


def paid_case_for(manifest, account_id, planted, selected, question, fallback):
    """Match the question and selected records to a snapshot owned by this account."""
    records = (set(demo.ledger_ids(question)) | set(selected)) - {account_id}
    for item in planted:
        if demo.accounts_of(manifest, item.scenario)[:1] != [account_id]:
            continue
        if records:
            ids = demo.scenario_of(manifest, item.scenario)["ids"]
            if records.issubset(record for group in ids.values() for record in group):
                return item.scenario
        elif question == item.for_account(account_id) or item.scenario == fallback:
            return item.scenario
    return None


def is_test_message(question: str) -> bool:
    return question.casefold().strip(" .!?") in TEST_MESSAGES


def submit_draft() -> None:
    """Clear the draft only after the question is accepted."""
    st.session_state["question"] = st.session_state.get("draft", "").strip()
    st.session_state["reveal_reply"] = bool(st.session_state["question"])
    st.session_state["submission_mode"] = st.session_state.get("investigation_mode", SCRIPTED_MODE)


def switch_account() -> None:
    """Another account signs in: new conversation, empty box, filters reset."""
    st.session_state.pop("live_run", None)
    st.session_state.pop("explore_payment", None)
    st.session_state.pop("question", None)
    st.session_state.pop(SELECTED_DRAFT, None)
    st.session_state.pop(SCRIPTED_QUESTION, None)
    st.session_state["turns"] = []
    st.session_state["thread_id"] = f"app-{uuid.uuid4().hex[:8]}"
    st.session_state["draft"] = ""
    st.session_state["selected"] = []
    for key in [k for k in st.session_state if str(k).startswith(("f_", "all-"))]:
        del st.session_state[key]


# ---- the Help panel ------------------------------------------------------------------------------------


def plain(text: str) -> str:
    """Agent or tool text as a literal in Markdown: `*`, `[sql:1]` and `$` do not become formatting."""
    return MARKDOWN_SPECIAL.sub(r"\\\1", text)


def depth_of(span: Span, spans: dict[str, Span]) -> int:
    depth, parent = 0, span.parent_run_id
    while parent is not None and parent in spans and depth < 12:
        depth, parent = depth + 1, spans[parent].parent_run_id
    return depth


def span_header(span: Span, depth: int) -> str:
    """A span's line: `run_type · name · latency · tokens`, indented by its depth in the tree."""
    parts = [f"`{display_label(span.run_type)}`", f"**{plain(display_label(span.name))}**"]
    if span.metadata.get("label"):  # a claim's verdict
        label = span.metadata["label"]
        parts.append(
            f":{VERDICT_COLORS.get(label, 'gray')}[{display_label(label)}] ({plain(str(span.metadata.get('check')))})"
        )
    if span.latency_ms is not None:
        parts.append(f"{span.latency_ms} ms")
    tokens = (span.metadata.get("tokens") or {}).get("total")
    if tokens:
        parts.append(f"{tokens} tokens")
    # Streamlit trims leading spaces in Markdown, so the indent is one bar per level
    indent = f":gray[{'│ ' * depth}]" if depth else ""
    return indent + f"{SPAN_ICONS[span.status]} " + " · ".join(parts)


def draw_span(span: Span, depth: int) -> None:
    """A trace node: the header always in view; the generated SQL, the error in red and the span's expanded JSON."""
    st.markdown(span_header(span, depth))
    if span.error:
        st.error(tr("This step failed.", "Esta etapa falhou."), icon=":material/error:")
    sql = ((span.outputs or {}).get("data") or {}).get("sql") if isinstance(span.outputs, dict) else None
    if span.run_type == TOOL_RUN_TYPE and isinstance(sql, str):
        st.code(sql, language="sql", wrap_lines=True)
    body = {
        "run_id": span.run_id,
        "parent_run_id": span.parent_run_id,
        "start_time": span.start_time,
        "end_time": span.end_time,
        "inputs": span.inputs,
        "outputs": span.outputs,
        "metadata": span.metadata,
    }
    st.json(body, expanded=True)


class TraceView:
    """The trace inside an `st.status`, drawn live: one node per span, in the order they started, replaced in place
    when the span ends. The block's title says what is running now."""

    def __init__(self, status: Any) -> None:
        self.status = status
        self.spans: dict[str, Span] = {}
        self.slots: dict[str, Any] = {}

    def add(self, span: Span) -> None:
        self.spans[span.run_id] = span
        if span.status == "running":
            # without `expanded`, updating the title collapses the block in the browser and the spans are hidden
            self.status.update(label=f"{display_label(span.run_type)} · {display_label(span.name)}", expanded=True)
        slot = self.slots.get(span.run_id)
        if slot is None:
            # `status.empty()` and not `with status:`: leaving a `with` block makes Streamlit mark it complete
            slot = self.slots[span.run_id] = self.status.empty()
        with slot.container():
            draw_span(span, depth_of(span, self.spans))


def final_spans(events: list[Span]) -> list[Span]:
    """The last version of each span, in the order they started: what is stored with the message."""
    latest: dict[str, Span] = {}
    for span in events:
        latest[span.run_id] = span  # a dict keeps the position of the first insertion
    return list(latest.values())


def trace_summary(spans: list[Span], *, failed: bool = False) -> tuple[str, str]:
    """The title of the trace and the block's state, taken from the root `investigate`."""
    root = next((s for s in spans if s.parent_run_id is None), None)
    if failed or (root and root.error):
        return tr("Investigation failed", "A investigação falhou"), INVESTIGATION_ERROR
    if root is None:
        return tr("Investigation finished", "Investigação concluída"), "complete"
    summary = (root.outputs or {}).get("summary")
    return display_trace_summary(str(summary)) if summary else tr(WORKING, "Consultando sua conta"), "complete"


def langsmith_links(spans: list[Span]) -> None:
    root = next((s for s in spans if s.parent_run_id is None), None)
    links = (root.metadata.get("langsmith") if root else None) or []
    if links:
        st.caption("LangSmith: " + ", ".join(f"[{plain(link['name'])}]({link['url']})" for link in links))


def show_trace(spans: list[Span]) -> None:
    """Show the stored trace with its summary and expanded run tree."""
    label, state = trace_summary(spans)
    by_id = {s.run_id: s for s in spans}
    with st.status(label, state=state, expanded=True):
        if is_pt():
            st.caption("Rastreamento original do agente, com dados no idioma de origem.")
        for span in spans:
            draw_span(span, depth_of(span, by_id))
    langsmith_links(spans)


def investigate_live(
    agent: Integrator, question: str, *, thread_id: str, context: str, show: bool
) -> tuple[InvestigationResult | None, list[Span]]:
    """Runs the investigation in a thread and, with `show`, draws each span as soon as it arrives.

    The tools call `on_event` from the graph's threads, and Streamlit only draws on the page's thread: the spans go
    through a queue and this function, on the page's thread, takes them off and draws them. Returns the result (or
    `None` if the investigation failed, after showing the error) and the spans, to store them with the message."""
    inbox: queue.Queue[Span] = queue.Queue()
    outcome: dict[str, Any] = {}

    def work() -> None:
        try:
            # The local run tree contains data that cannot leave the demo process.
            with tracing_context(enabled=False, parent=False):
                outcome["result"] = investigate(
                    agent, question, thread_id=thread_id, context=context, on_event=inbox.put
                )
        except Exception as exc:
            # Exception messages can contain input or provider details.
            log.error("Investigation failed (%s)", type(exc).__name__)
            outcome[INVESTIGATION_ERROR] = True

    worker = threading.Thread(target=work, name="ledgerlens-investigation", daemon=True)
    started = monotonic_ns()
    worker.start()
    events: list[Span] = []
    status = st.status(tr(WORKING, "Consultando sua conta"), expanded=True) if show else None
    view = TraceView(status) if status is not None else None
    spinner = st.spinner(tr(WORKING, "Consultando sua conta")) if status is None else None
    if spinner is not None:
        spinner.__enter__()
    try:
        while worker.is_alive() or not inbox.empty():
            try:
                span = inbox.get(timeout=0.1)
            except queue.Empty:
                continue
            events.append(span)
            if view is not None:
                view.add(span)
    finally:
        if spinner is not None:
            spinner.__exit__(None, None, None)
    worker.join()
    duration_ms = (monotonic_ns() - started) // NANOSECONDS_PER_MILLISECOND
    spans = final_spans(events)
    queue_investigation(
        succeeded=INVESTIGATION_ERROR not in outcome,
        duration_ms=duration_ms,
        span_count=len(spans),
        tool_count=sum(span.run_type == TOOL_RUN_TYPE for span in spans),
    )
    if status is not None:
        label, state = trace_summary(spans, failed=INVESTIGATION_ERROR in outcome)
        status.update(label=label, state=state, expanded=True)
        langsmith_links(spans)
    if INVESTIGATION_ERROR in outcome:
        st.error(
            tr(
                "The investigation failed. Review your question and try again.",
                "A investigação falhou. Confira sua pergunta e tente de novo.",
            )
        )
        return None, spans
    return outcome["result"], spans


def render_result(result: InvestigationResult, observer: bool, statement_ids: set[str] | None = None) -> None:
    """The support reply; with `observer`, also the citations and the ledger records the agent read.

    The trace, above the answer, already shows each tool with its arguments and envelope, each verdict and the review
    reason; here goes only what it does not show."""
    if not CITATION.sub("", result.answer).strip():
        st.markdown(
            tr(
                "The investigation returned no answer. Try asking about a specific payment or refund.",
                "A investigação não retornou uma resposta. Tente perguntar sobre um pagamento ou reembolso específico.",
            )
        )
        return
    if result.answer == OFFLINE_REFUSAL:  # nothing was looked up: there is nothing to verify or review
        st.markdown(
            tr(OFFLINE_REFUSAL, "Só posso responder às perguntas sugeridas nesta demonstração offline de pagamentos.")
        )
        return
    translated = translated_answer(result.answer) if is_pt() else None
    answer = translated or display_english_answer(result.answer)
    if is_pt() and not translated:
        st.caption("Resposta original do agente.")
    if observer:
        st.markdown(CITATION.sub(lambda m: f" :gray[\\[{m.group(1)}\\]]", answer))
    else:
        st.markdown(CITATION.sub("", answer))
    if translated:
        with st.expander("Resposta original em inglês", expanded=True):
            st.text(result.answer if observer else CITATION.sub("", result.answer))
    if not observer:
        if result.requires_human_review:
            st.caption(
                tr(
                    "A support specialist will also look at this case.",
                    "Um especialista de atendimento também analisará este caso.",
                )
            )
        return
    read = demo.ids_read(result)
    if statement_ids is not None:
        read.intersection_update(statement_ids)
    if read:
        st.caption(f"{tr('Ledger records read', 'Registros consultados')}: {', '.join(sorted(read))}")


def keep_key_alive() -> None:
    """Beat for the visitor's key from every view, not only from the one that holds the key panel.

    Why: the API drops a key that gets no beat for its idle time. The beat used to start only where the panel is
    drawn, so a visitor who read Recordings or Project details for a few minutes lost the key. The key stays in this
    session's `session_state`, so a reload or a new tab still starts without one.
    """
    if st.session_state.get("credential"):
        from app.interactive_views import _keep_key_alive

        _keep_key_alive()


@st.fragment(run_every=LIVE_POLL_SECONDS)
def watch_live_turn(turn: dict[str, Any]) -> None:
    """Refresh only the unfinished answer; unlock the composer when the API reports completion."""
    from app.interactive_views import render_live_status

    terminal = render_live_status()
    if terminal:
        turn["live_result"] = terminal
        st.session_state["reveal_reply"] = True
        st.rerun()
    elif not st.session_state.get("live_run"):
        st.rerun()


def show_turn(turn: dict[str, Any], observer: bool, statement_ids: set[str]) -> None:
    """A turn already answered: the question and, below it, the assistant's reply."""
    with st.chat_message("user", avatar=USER_AVATAR):
        st.markdown(display_question(turn["question"]))
        if turn.get("selected"):
            st.caption(f"{tr('About', 'Sobre')} {', '.join(turn['selected'])}")
    with st.chat_message("assistant", avatar=ASSISTANT_AVATAR):
        if "notice" in turn:
            st.markdown(display_value(turn["notice"]))
            return
        if "live_id" in turn:
            from app.interactive_views import RUN_STATUS_PT, live_answer, render_live_status

            st.caption(tr("OpenAI investigation", "Investigação com OpenAI"))
            if is_pt():
                st.caption("Resposta e dados originais da execução.")
            terminal = turn.get("live_result")
            if terminal:
                status = terminal["status"]
                fallback = tr(f"Run status: {status}", f"Situação da execução: {RUN_STATUS_PT.get(status, status)}")
                message = live_answer(terminal) or terminal.get("error") or fallback
            if turn["live_id"] == st.session_state.get("live_run"):
                if terminal:
                    if not render_live_status():
                        st.write(message)
                else:
                    watch_live_turn(turn)
            elif terminal:
                st.write(message)
            else:
                st.warning(
                    tr(
                        "This run is no longer available in this session.",
                        "Esta execução não está mais disponível nesta sessão.",
                    )
                )
            return
        if observer and turn.get("trace"):
            show_trace(turn["trace"])
        render_result(turn["result"], observer, statement_ids)


# ---- the portal ----------------------------------------------------------------------------------------


def initials(name: str) -> str:
    parts = [p for p in re.split(r"\s+", name) if p[:1].isalpha()]
    return (parts[0][0] + (parts[-1][0] if len(parts) > 1 else "")).upper() if parts else "?"


def account_identity(account: Account, profile: dict[str, Any]) -> None:
    with st.container(horizontal=True, vertical_alignment="center", gap="small"):
        st.html(f'<div class="ll-avatar">{initials(account.name)}</div>', width="content")
        plan = (
            tr("Personal account", "Conta pessoal")
            if account.kind == "customer"
            else f"{tr('Business account', 'Conta comercial')}, {display_value(profile['category'])}"
        )
        st.markdown(
            f":gray[{tr('Signed in as', 'Conta conectada')}]  \n**{account.name}**  \n:gray[{plan}, {account.id}]"
        )


def account_card(account: Account, lines: list[dict[str, Any]]) -> None:
    with st.container(border=True, key="account-card"):
        for cell, (label, value) in zip(st.columns(3), demo.account_summary(lines, account.kind), strict=True):
            cell.metric(display_label(label), display_value(value))


def line_label(line: dict[str, Any], kind: str, marks: dict[str, set[str]]) -> str:
    """The entry heading: amount first, then what it is, the date and the status pill; demo marks at the end."""
    label, color = demo.status_pill(line)
    parts = [
        f"**{display_value(demo.money(line['amount'], line['currency']))}**",
        line_title(line, kind),
        f":gray[{display_value(demo.nice_date(line['date']))}]",
        f":{color}-badge[{display_label(label)}]",
    ]
    if line["id"] in marks["asked"]:
        parts.append(f":blue-badge[{tr('asked about', 'pergunta feita')}]")
    if line["id"] in marks["read"]:
        parts.append(f":orange-badge[{tr('read by assistant', 'consultado pelo assistente')}]")
    return " ".join(parts)


def render_lines(tab: str, lines: list[dict[str, Any]], account: Account, marks: dict[str, set[str]]) -> None:
    """One tab of activity: a line per record, opened for its details and "Ask about this"."""
    if not lines:
        empty = {
            "activity": tr("No activity to show.", "Nenhuma atividade para exibir."),
            "refunds": tr("No refunds to show.", "Nenhum reembolso para exibir."),
            "disputes": tr("No disputes to show.", "Nenhuma contestação para exibir."),
            "payouts": tr("No payouts to show.", "Nenhum repasse para exibir."),
        }
        st.caption(empty[tab])
        return
    manifest = demo.load_manifest()
    visible = lines if st.session_state.get(f"all-{tab}") else lines[:PAGE_SIZE]
    for line in visible:
        with st.expander(line_label(line, account.kind, marks), key=f"line-{tab}-{line['id']}", expanded=True):
            st.markdown(f":gray[{display_label(demo.ID_LABELS[line['type']])}] `{line['id']}`")
            cells = st.columns(2)
            for index, (name, value) in enumerate(demo.line_details(line, account.kind)):
                with cells[index % len(cells)]:
                    st.caption(display_label(name))
                    st.markdown(display_value(value))
            question = demo.ask_question(line, account.id, manifest)
            scripted = demo.offline_script(question, manifest) is not None
            available = scripted or st.session_state.get("investigation_mode") == OPENAI_MODE
            payment = next((rid for rid in line["ids"] if rid.startswith("TX-")), None)
            with st.container(horizontal=True, gap="small"):
                st.button(
                    tr("Ask about this", "Perguntar sobre este registro"),
                    key=f"ask-{tab}-{line['id']}",
                    help=f"{tr('Prepare this question', 'Preparar esta pergunta')}: {display_question(question)}"
                    if available
                    else display_value(OFFLINE_ASK_HELP),
                    on_click=fill_draft,
                    args=(question, [line["id"]]),
                    type="primary",
                    disabled=not available,
                )
                if payment:
                    st.button(
                        tr("Explore data", "Explorar dados"),
                        key=f"explore-{tab}-{line['id']}",
                        on_click=open_data,
                        args=(payment, CURRENT_ACCOUNT),
                    )
            if line["id"] in st.session_state["selected"]:
                st.caption(tr("Your question is ready to review.", "Sua pergunta está pronta para revisão."))
    if len(visible) < len(lines):
        st.button(
            f"{tr('Show all', 'Mostrar todos')} {len(lines)}",
            key=f"show-all-{tab}",
            type="tertiary",
            on_click=show_all,
            args=(tab,),
        )


def render_portal(account: Account, lines: list[dict[str, Any]], marks: dict[str, set[str]]) -> None:
    st.markdown(tr("#### Your activity", "#### Sua atividade"))
    with st.expander(tr("Filters", "Filtros"), icon=":material/filter_list:", expanded=True):
        period, status, search = st.columns([1, 1.4, 1])
        period.selectbox(
            tr("Period", "Período"),
            list(demo.PERIODS),
            key=localized_key("f_period"),
            format_func=partial(display_label, portuguese=is_pt()),
        )
        status.multiselect(
            tr("Status", "Status"),
            sorted({demo.status_pill(line)[0] for line in lines}),
            key=localized_key("f_status"),
            format_func=partial(display_label, portuguese=is_pt()),
            placeholder=tr("Any status", "Qualquer status"),
        )
        search.text_input(
            tr("Search by ID", "Buscar por ID"), key="f_search", placeholder=tr("Search by ID", "Buscar por ID")
        )
        default_period = next(iter(demo.PERIODS))
        if st.session_state.f_status or st.session_state.f_search or st.session_state.f_period != default_period:
            st.button(
                tr("Clear filters", "Limpar filtros"),
                key="activity-reset",
                on_click=st.session_state.update,
                args=({"f_period": default_period, "f_status": [], "f_search": ""},),
            )
    shown = demo.filter_lines(
        lines,
        period=st.session_state["f_period"],
        statuses=st.session_state["f_status"],
        search=st.session_state["f_search"],
    )
    names = ["activity", "refunds", "disputes"] + (["payouts"] if account.kind == "merchant" else [])
    groups = {
        name: [x for x in shown if (x["type"] != "Payout" if TABS[name] is None else x["type"] == TABS[name])]
        for name in names
    }
    st.caption(
        tr(
            f"Newest first. {len(shown)} of {len(lines)} records match the filters.",
            f"Mais recentes primeiro. {len(shown)} de {len(lines)} registros correspondem aos filtros.",
        )
    )
    for tab, name in zip(
        localized_tabs("activity_tabs", [f"{display_label(n.capitalize())} ({len(groups[n])})" for n in names]),
        names,
        strict=True,
    ):
        with tab:
            render_lines(name, groups[name], account, marks)
    marked = sorted(marks["asked"] | marks["read"])
    if marked:  # a soft background on the lines asked about or read, for the demo viewer
        selectors = ", ".join(f".st-key-line-{name}-{i}" for name in names for i in marked)
        st.html(f"<style>{selectors} {{ background: rgba(250, 170, 40, 0.12); border-radius: 0.5rem; }}</style>")


INVESTIGATIONS = "investigations"
RECORDINGS = "recordings"
DATA_PAGE = "explore-data"
PROJECT_PAGE = "project-details"
LEGACY_SIMULATOR_PAGE = "visitor-sandbox"
REVIEW_PAGE = "review-cases"
# Links in the delivered report still carry the first id of this view, so it resolves to the same page.
LEGACY_REVIEW_PAGE = "langgraph-review"
VIEW_PARAM = "view"
REVIEW_CASE_PARAM = "caso"
REVIEW_THREAD_PARAM = "thread"
FULL_SAMPLE = "Full sample database"
CURRENT_ACCOUNT = "Current demo account"
EXPLORER_ASK_FAILED = "explorer_ask_failed"


def open_data(payment_id=None, scope=FULL_SAMPLE) -> None:
    st.session_state.update(explore_payment=payment_id, data_scope=scope, go_to=DATA_PAGE)


def account_picker(accounts, pending_live: bool) -> None:
    with st.popover(tr("Switch demo account", "Trocar conta"), icon=":material/swap_horiz:", width="stretch"):
        st.selectbox(
            tr("Signed in as", "Conta conectada"),
            list(accounts),
            key="account",
            persist_state="session",
            format_func=lambda i: account_label(accounts[i]),
            on_change=switch_account,
            disabled=pending_live,
        )


def render_account_data() -> None:
    from app.data_explorer import render_explorer

    st.title(tr("Explore data", "Explorar dados"))
    ask_failed = st.session_state.pop(EXPLORER_ASK_FAILED, False)
    st.session_state.setdefault("data_scope", FULL_SAMPLE)
    scope = st.radio(
        tr("Data scope", "Escopo dos dados"),
        [FULL_SAMPLE, CURRENT_ACCOUNT],
        key=localized_key("data_scope"),
        horizontal=True,
        format_func=partial(display_label, portuguese=is_pt()),
    )
    if scope == FULL_SAMPLE:
        st.caption(
            tr(
                "All demo accounts and events. Browse the sample without an OpenAI key.",
                "Todas as contas e eventos de demonstração. Explore a amostra sem uma chave OpenAI.",
            )
        )
        render_explorer(sample_ledger(), "sample", None, None, full_sample=True)
        return

    accounts = {account.id: account for account in portal_accounts()}
    if not accounts:
        st.warning(
            tr(
                "No demo accounts are available in the sample ledger.",
                "Não há contas de demonstração disponíveis na base de exemplo.",
            )
        )
        return
    st.session_state.setdefault("account", DEFAULT_ACCOUNT if DEFAULT_ACCOUNT in accounts else next(iter(accounts)))
    account = accounts[st.session_state["account"]]
    title, switch = st.columns([3, 1.2], vertical_alignment="center")
    title.caption(f"{account.name} · {account.id} · {tr('Sample ledger', 'Base de exemplo')}")
    with switch:
        account_picker(accounts, has_pending_turn())
    path = account_ledger(account.id)

    def ask_record(question, ids):
        try:
            lines = account_statement(path, account.id)
        except psycopg.OperationalError:
            # The button callback runs before the page's error handler.
            st.session_state[EXPLORER_ASK_FAILED] = True
            return
        record = next((line for line in lines if line["id"] == ids[0]), None) if ids else None
        if record:
            question = demo.ask_question(record, account.id, demo.load_manifest())
        fill_draft(question, ids)
        st.session_state["go_to"] = INVESTIGATIONS

    render_explorer(path, account.id, st.session_state.get("explore_payment"), ask_record)
    if ask_failed:
        st.error(
            tr(
                "Could not prepare the question. Check the PostgreSQL connection, "
                "then select Ask about this record again.",
                "Não foi possível preparar a pergunta. Verifique a conexão com o PostgreSQL e "
                "selecione Perguntar sobre este registro novamente.",
            )
        )


def has_pending_turn() -> bool:
    return any(
        "live_id" in turn and turn["live_id"] == st.session_state.get("live_run") and not turn.get("live_result")
        for turn in st.session_state.get("turns", [])
    )


def render_payments() -> None:
    from app.interactive_views import CASE_SIMULATOR, render_live_settings, render_live_status, submit_live_question

    manifest = demo.load_manifest()
    accounts = {a.id: a for a in portal_accounts()}
    if not accounts:
        st.warning(
            tr(
                "No demo accounts are available in the sample ledger.",
                "Não há contas de demonstração disponíveis na base de exemplo.",
            )
        )
        return
    st.session_state.setdefault("account", DEFAULT_ACCOUNT if DEFAULT_ACCOUNT in accounts else next(iter(accounts)))
    st.session_state.setdefault("turns", [])
    st.session_state.setdefault("selected", [])
    st.session_state.setdefault("thread_id", f"app-{uuid.uuid4().hex[:8]}")

    if st.session_state.pop("clear_sent_draft", False):
        st.session_state["draft"] = ""
    if st.session_state["selected"]:
        current_draft = st.session_state.get("question", st.session_state.get("draft", "")).strip()
        if current_draft != st.session_state.get(SELECTED_DRAFT):
            mentioned = set(demo.ledger_ids(current_draft))
            st.session_state["selected"] = [record for record in st.session_state["selected"] if record in mentioned]
    pending_live = has_pending_turn()
    if requested := st.session_state.pop("requested_answer_mode", None):
        st.session_state["investigation_mode"] = requested
    mode = st.session_state.setdefault("investigation_mode", SCRIPTED_MODE)
    paid = mode == OPENAI_MODE
    with st.container(key="paid-answer-mode" if paid else "answer-mode", horizontal=True, vertical_alignment="center"):
        indicator = (
            tr("OpenAI · Using your key", "OpenAI · Usando sua chave")
            if paid
            else tr("Scripted demo · No API charges", "Demonstração roteirizada · Sem cobranças de API")
        )
        icon = ":material/key:" if paid else ":material/shield:"
        st.markdown(f"{icon} **{indicator}**")
        if paid:
            st.button(
                tr("Switch to demo", "Voltar à demonstração"),
                disabled=pending_live,
                on_click=st.session_state.update,
                args=({"requested_answer_mode": SCRIPTED_MODE},),
            )
            configure = st.button(tr("Configure OpenAI", "Configurar OpenAI"), disabled=pending_live)
        else:
            action = (
                tr("Why is OpenAI unavailable?", "Por que a OpenAI está indisponível?")
                if offline()
                else tr("Use my OpenAI key", "Usar minha chave OpenAI")
            )
            st.button(action, key="use-openai", on_click=request_openai)
            configure = st.session_state.pop("configure_requested", False)
    ready = render_live_settings(configure=configure, active=paid, renew=False)
    if paid and not st.session_state.get("credential"):
        st.session_state["requested_answer_mode"] = SCRIPTED_MODE
        st.rerun()
    account = accounts[st.session_state["account"]]
    brand, identity, switch = st.columns([2, 2, 1.5], vertical_alignment="center")
    with brand.container(key="brand"):
        st.title(tr("Investigations", "Investigações"), anchor=False)
        st.caption(tr("Sample payments · Account investigation", "Pagamentos de exemplo · Investigação da conta"))
    with identity:
        account_identity(account, load_account_profile(account_ledger(account.id), account.id))
    with switch:
        account_picker(accounts, pending_live)

    lines = account_statement(account_ledger(account.id), account.id)
    statement_ids = {i for line in lines for i in [line["id"], *line["ids"]]}
    turns = st.session_state["turns"]
    st.session_state.setdefault("observer", False)
    observer = bool(st.session_state["observer"])
    last = turns[-1] if turns else None
    marks: dict[str, set[str]] = {"asked": set(), "read": set()}
    if observer:
        marks["read"] = demo.ids_read(last["result"]) if last and "result" in last else set()
        marks["asked"] = set(st.session_state["selected"]) | (set(demo.ledger_ids(last["question"])) if last else set())

    questions = demo.account_questions(account.id, manifest)
    featured = questions[0] if questions else None
    planted = [item for item in demo.planted(manifest) if account.id in demo.accounts_of(manifest, item.scenario)]
    featured_case = next((item for item in planted if item.lines and item.for_account(account.id) == featured), None)
    linked_case = featured_case
    if last:
        # Paid turns record the actual snapshot. A free question can mention the same payment for another reason.
        scenario = last.get("scenario")
        if scenario:
            matches = [item for item in planted if item.scenario == scenario]
        else:
            matches = [item for item in planted if item.for_account(account.id) == last["question"]]
        linked_case = matches[0] if len(matches) == 1 else None
    case = demo.scenario_of(manifest, linked_case.scenario) if linked_case else None
    truth = case["truth"] if case else {}
    account_card(account, lines)
    investigation = st.container(key="help")
    activity = st.container(key="account-statement")
    # Keep the statement visible while the answer is generated in the investigation above it.
    with activity:
        render_portal(account, lines, marks)

    with investigation:
        fallback = (last or {}).get("scenario") or (featured_case.scenario if featured_case else None)
        paid_scenario = paid_case_for(
            manifest, account.id, planted, st.session_state["selected"], st.session_state.get("draft", ""), fallback
        )
        editor, examples = st.columns([1.3, 1], gap="medium")
        with editor, st.container(key="composer"):
            st.subheader(tr("Your question", "Sua pergunta"), anchor="help")
            if paid and not paid_scenario:
                st.info(
                    tr(
                        "This case supports scripted answers for this account. Switch to demo to investigate it.",
                        "Volte à demonstração para investigar este caso com respostas roteirizadas.",
                    )
                )
            if not paid:
                st.caption(
                    tr(
                        "Try a suggested question for a scripted answer.",
                        "Escolha uma pergunta sugerida para ver a resposta roteirizada.",
                    )
                    if offline()
                    else display_value(PAYMENTS_MODE)
                )
            st.text_area(
                tr("Question", "Pergunta"),
                key="draft",
                height=136,
                persist_state="session",
                placeholder=tr("Type your question", "Digite sua pergunta"),
                label_visibility="collapsed",
            )
            with st.container(horizontal=True, vertical_alignment="center", horizontal_alignment="distribute"):
                st.toggle(
                    tr("Show the agent trace", "Mostrar o rastreamento do agente"),
                    key="observer",
                    help=tr(
                        "See calls to models and tools, evidence checks and escalations for each answer.",
                        "Veja as chamadas ao modelo e às ferramentas, as verificações de fontes e os "
                        "encaminhamentos de cada resposta.",
                    ),
                )
                st.button(
                    tr("Send to OpenAI", "Enviar para OpenAI") if paid else tr("Send", "Enviar"),
                    key="send",
                    type="primary",
                    on_click=submit_draft,
                    disabled=paid
                    and (
                        pending_live
                        or (not is_test_message(st.session_state.get("draft", "")) and (not ready or not paid_scenario))
                    ),
                )
            if "question" in st.session_state and not st.session_state["question"]:
                st.info(tr("Type a question or choose a sample.", "Digite uma pergunta ou escolha um exemplo."))
            if st.session_state.pop("focus_draft", False):
                st.toast(
                    tr("Review your question, then press Send.", "Revise sua pergunta e selecione Enviar."),
                    icon=":material/support_agent:",
                )
                st.html(FOCUS_DRAFT, unsafe_allow_javascript=True)
            st.caption(
                tr(
                    AI_DISCLOSURE,
                    "A resposta é produzida por um agente de IA, e uma pessoa revisa os casos que precisam de revisão.",
                )
            )
        with examples, st.container(key="examples"):
            highlighted = featured if not turns else None
            if highlighted:
                with st.container(border=True, key="featured-case"):
                    st.subheader(display_question(featured))
                    if "charge_brl" in truth and "refund_brl" in truth:
                        st.caption(
                            f"{tr('Paid', 'Pago')} {display_value('BRL ' + str(truth['charge_brl']))} · "
                            f"{tr('Refunded', 'Reembolsado')} {display_value('BRL ' + str(truth['refund_brl']))}"
                        )
                    payment = (
                        next((rid for rid in featured_case.lines if rid.startswith("TX-")), None)
                        if featured_case
                        else None
                    )
                    with st.container(horizontal=True, gap="small"):
                        st.button(
                            tr("Use this question", "Usar esta pergunta"),
                            key="featured",
                            type="secondary",
                            on_click=fill_draft,
                            args=(featured, demo.ledger_ids(featured)),
                        )
                        st.button(
                            tr("Explore data", "Explorar dados"),
                            key="explore-featured",
                            icon=":material/table_view:",
                            on_click=open_data,
                            args=(payment, CURRENT_ACCOUNT),
                        )
            examples_to_show = [q for q in questions if q != highlighted]
            if examples_to_show:
                heading = (
                    tr("More sample questions", "Mais perguntas de exemplo")
                    if highlighted
                    else tr("Sample questions", "Perguntas de exemplo")
                )
                with st.expander(heading, expanded=True):
                    for index, text in enumerate(examples_to_show):
                        st.button(
                            display_question(text),
                            key=f"suggestion-{index}",
                            width="stretch",
                            on_click=fill_draft,
                            args=(text, []),
                        )
        talking = bool(turns) or bool(st.session_state.get("question"))
        chat = st.container(height=CHAT_HEIGHT, key="chat", autoscroll=True) if talking else st.container()
        with chat:
            for turn in turns:
                show_turn(turn, observer, statement_ids)

        if turns and not st.session_state.get("question") and st.session_state.pop("reveal_reply", False):
            st.html(REVEAL_REPLY, unsafe_allow_javascript=True)

        if (paid or st.session_state.get("credential")) and not st.session_state.get("live_run"):
            render_live_status()
        question = st.session_state.pop("question", "")

        if question and st.session_state.pop("submission_mode", mode) == mode:
            selected = list(st.session_state["selected"])
            if is_test_message(question):
                turns.append({"question": question, "notice": SCOPE_REPLY, "selected": []})
                st.session_state.update(selected=[], clear_sent_draft=True)
                st.rerun()
            if paid:
                if not ready or not paid_scenario or pending_live:
                    return
                run_id = submit_live_question(paid_scenario, account.id, question)
                if run_id:
                    turns.append(
                        {"question": question, "live_id": run_id, "selected": selected, "scenario": paid_scenario}
                    )
                    st.session_state["selected"] = []
                    st.session_state["clear_sent_draft"] = True
                    st.rerun()
                return
            # Match the recorded script only while the visitor has kept the suggested wording intact.
            if question == st.session_state.get(SELECTED_DRAFT):
                question = st.session_state.get(SCRIPTED_QUESTION, question)
            elif is_pt():
                question = next((q for q in questions if display_question(q) == question), question)
            with chat:
                with st.chat_message("user", avatar=USER_AVATAR):
                    st.markdown(display_question(question))
                try:
                    agent = ask_agent(question, account.id)
                except ConfigError:
                    st.error(
                        tr(
                            "Could not start the agent. Check the configuration and try again.",
                            "Falha ao iniciar o agente. Verifique a configuração e tente de novo.",
                        )
                    )
                    return
                context = demo.account_context(account.id, account.kind, account.name, selected)
                with st.chat_message("assistant", avatar=ASSISTANT_AVATAR):
                    result, spans = investigate_live(
                        agent, question, thread_id=st.session_state["thread_id"], context=context, show=observer
                    )
                    if result is None:
                        turns.append(
                            {
                                "question": question,
                                "notice": "The investigation could not finish. Please try again.",
                                "selected": selected,
                            }
                        )
                        return
                    render_result(result, observer, statement_ids)
            turns.append(
                {"question": question, "result": result, "selected": selected, "context": context, "trace": spans}
            )
            st.session_state.update(selected=[], clear_sent_draft=True)
            st.rerun()  # draws the activity again with the lines the assistant read

    if case:

        def open_case(destination):
            if destination == RECORDINGS:
                st.session_state["replay_target"] = ("replay", case["id"])
            else:
                st.query_params["case"] = case["id"]
            st.session_state["go_to"] = destination

        with st.container(horizontal=True):
            recording_label = (
                tr("See the recorded calculation", "Ver o cálculo gravado")
                if "gap_brl" in truth
                else tr("See the recording", "Ver a gravação")
            )
            st.button(recording_label, key="recording-link", on_click=open_case, args=(RECORDINGS,))
            st.button(
                tr("Simulate a change to this case", "Simular uma alteração neste caso"),
                key="sandbox-link",
                on_click=open_case,
                args=(CASE_SIMULATOR,),
            )


def main(*, review_page: tuple[str, Callable[[], None]] | None = None) -> None:
    from app.artifact_views import render_engineering, render_evaluation, render_proof, render_replay
    from app.interactive_views import CASE_SIMULATOR, CASE_SIMULATOR_TITLE, render_sandbox
    from app.project_view import REPOSITORY_URL, render_project

    if review_page is None and environ.get("LEDGERLENS_PUBLIC_REVIEW") == "1":
        from app.case_review import render_review
        from app.review_views import CATALOGS

        review_page = (CATALOGS[language()]["navigation"], partial(render_review, public=True))
    pages = {
        INVESTIGATIONS: (tr("Investigations", "Investigações"), render_payments),
        DATA_PAGE: (tr("Explore data", "Explorar dados"), render_account_data),
        PROJECT_PAGE: (tr("Project details", "Detalhes do projeto"), render_project),
        RECORDINGS: (tr("Recordings", "Gravações"), render_replay),
        CASE_SIMULATOR: (tr(CASE_SIMULATOR_TITLE, "Simulador de casos"), render_sandbox),
        "evaluation": (tr("Evaluation", "Avaliação"), render_evaluation),
        "proof-artifacts": (tr("Proof artifacts", "Artefatos de evidência"), render_proof),
        "engineering": (tr("Engineering", "Engenharia"), render_engineering),
    }
    navigation = (INVESTIGATIONS, DATA_PAGE, RECORDINGS, CASE_SIMULATOR, PROJECT_PAGE)
    requested = st.query_params.get(VIEW_PARAM)
    page = st.session_state.pop("go_to", None) or requested
    if review_page is not None:
        pages[REVIEW_PAGE] = review_page
        navigation += (REVIEW_PAGE,)
        if page is None and (REVIEW_CASE_PARAM in st.query_params or REVIEW_THREAD_PARAM in st.query_params):
            page = REVIEW_PAGE
    if page == LEGACY_SIMULATOR_PAGE:
        page = CASE_SIMULATOR
    if page == LEGACY_REVIEW_PAGE and review_page is not None:
        page = REVIEW_PAGE
    if page not in pages:
        page = INVESTIGATIONS
    title, render = pages[page]
    st.set_page_config(page_title=f"{title} | {BRAND}", page_icon=":material/payments:", layout="wide")
    st.html(STYLE)

    def navigate(destination):
        st.query_params[VIEW_PARAM] = destination

    if requested != page:
        navigate(page)
    with st.container(horizontal=True, gap="small", key="demo-navigation", vertical_alignment="center"):
        st.html('<div class="ll-wordmark"><span aria-hidden="true"></span>LedgerLens</div>', width="content")
        section = page if page in navigation else PROJECT_PAGE
        for target in navigation:
            enter_data = target == DATA_PAGE and page != DATA_PAGE
            label, _ = pages[target]
            st.button(
                label,
                key=f"nav-{target}",
                on_click=open_data if enter_data else navigate,
                args=() if enter_data else (target,),
                type="primary" if section == target else "tertiary",
            )
        st.link_button(
            "GitHub",
            REPOSITORY_URL,
            icon=":material/open_in_new:",
            help=tr("Open the LedgerLens repository", "Abrir o repositório do LedgerLens"),
        )
        language_selector()
    focus_question = page == INVESTIGATIONS and st.session_state.get("focus_draft")
    if st.session_state.get("last_portal_page", page) != page and not focus_question:
        st.html(REVEAL_PAGE, unsafe_allow_javascript=True)
    st.session_state["last_portal_page"] = page
    if page == RECORDINGS:
        st.caption(
            tr(
                AI_DISCLOSURE,
                "A resposta é produzida por um agente de IA, e uma pessoa revisa os casos que precisam de revisão.",
            )
        )
    try:
        keep_key_alive()
        render()
    except psycopg.OperationalError:
        if page not in (INVESTIGATIONS, DATA_PAGE):
            raise
        st.error(
            tr(
                "The sample ledger is unavailable. Check the PostgreSQL connection and configuration, "
                "then select Retry.",
                "Dados indisponíveis. Confira a conexão e a configuração do PostgreSQL e tente novamente.",
            )
        )
        st.button(tr("Retry", "Tentar novamente"))  # Streamlit reruns this page when the button is clicked.


if __name__ == "__main__":
    main()
