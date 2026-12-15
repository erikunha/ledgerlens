"""Drive private branch changes and credential consent through Streamlit's widget interface."""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest

from ledgerlens.api.wiring import build_wired_app
from ledgerlens.config import Settings
from ledgerlens.sandbox.store import FileBranchStore

ROUTE_CAPTION = (
    "LedgerLens routes each step to a model: GPT-4.1 mini plans, rewrites policy searches, checks claims and "
    "writes the answer; GPT-4.1 writes the SQL. These calls use your key and count toward your run limits."
)
RUN_BODY_FIELDS = {
    "mode",
    "scenario_id",
    "sandbox_id",
    "expected_revision",
    "account_id",
    "question",
    "variant",
    "credential_handle",
    "limits",
}


def _button(page, label):
    return next(button for button in page.button if button.label == label)


def _page(view, client, *, case=None):
    script = f"from app.interactive_views import {view}\n{view}()"
    if view == "render_live":
        script = """
import streamlit as st
from app.interactive_views import render_live_settings, render_live_status, submit_live_question
configure = st.button("Configure OpenAI")
ready = render_live_settings(configure=configure)
if ready:
    st.success("OpenAI key connected")
if st.button("Send", disabled=not ready):
    submit_live_question("S02", "C-0002", "My edited question")
    st.rerun()
render_live_status()
"""
    page = AppTest.from_string(script, default_timeout=30)
    page.session_state["_visitor_http"] = client
    if case is not None:
        page.query_params["case"] = case
    return page.run()


def test_private_branch_preview_commit_undo_reset(tmp_path):
    with TestClient(build_wired_app(runtime_dir=tmp_path, store=FileBranchStore(tmp_path / "sandbox"))) as client:
        page = _page("render_sandbox", client)
        assert "Revision 0 · S01" in page.caption[0].value
        _button(page, "Preview change").click().run()
        assert [(item.label, item.value) for item in page.metric] == [
            ("Current refund", "BRL 549.31"),
            ("Proposed refund", "BRL 541.25"),
        ]
        _button(page, "Commit change").click().run()
        assert page.metric[1].value == "BRL 541.25"
        assert "Revision 1" in page.caption[0].value
        _button(page, "Undo last change").click().run()
        assert "Revision 0" in page.caption[0].value
        _button(page, "Preview change").click().run()
        _button(page, "Commit change").click().run()
        _button(page, "Reset to published case").click().run()
        assert "Revision 0" in page.caption[0].value
        _button(page, "End session").click().run()
        assert not page.exception
        for _ in range(2):
            assert "visitor" not in page.session_state
            assert not any(button.label == "Preview change" for button in page.button)
            assert not client.cookies
            page.run()
        _button(page, "Start a new session").click().run()
        assert "Revision 0 · S01" in page.caption[0].value
        assert not client.cookies


def test_offline_live_view_accepts_no_key(tmp_path):
    with TestClient(build_wired_app(runtime_dir=tmp_path, store=FileBranchStore(tmp_path / "sandbox"))) as client:
        page = _page("render_live", client)
        assert not page.exception
        assert "offline" in page.info[0].value.lower()
        assert not page.text_input


def test_live_consent_budget_cancel_and_forget(monkeypatch):
    import json

    import httpx

    from app import interactive_views

    monkeypatch.setattr(interactive_views, "offline", lambda: False)
    calls = []
    cancelled = False

    def backend(request):
        nonlocal cancelled
        path = request.url.path
        payload = json.loads(request.content) if request.content else None
        calls.append((path, payload))
        if path == "/v1/credentials" and payload["api_key"] == "rejected-fixture":
            return httpx.Response(422, json={"message": "Enter the test key again."})
        if path.endswith("/cancel"):
            cancelled = True
            body = {}
        elif path.endswith("/run_demo"):
            body = {"status": "cancelled" if cancelled else "running"}
        else:
            body = {
                "/v1/sessions": {"id": "visitor"},
                "/v1/models": {
                    "models": [],
                    "model_selection": "server_routed",
                    "route": {
                        "provider": "openai",
                        "slots": [
                            {"slot": "agent", "task": "answer", "model_id": "fixture-light"},
                            {"slot": "triage", "task": "plan", "model_id": "fixture-light"},
                            {"slot": "sql", "task": "query", "model_id": "fixture-capable"},
                            {"slot": "policy", "task": "rewrite", "model_id": "fixture-light"},
                            {"slot": "verifier", "task": "check", "model_id": "fixture-light"},
                        ],
                        "models": [
                            {
                                "model_id": "fixture-light",
                                "display_name": "Fixture light",
                                "pricing": {"input_per_1m_usd": "0.11", "output_per_1m_usd": "0.22"},
                                "price_note": "the price was verified on 2026-12-01 and comes from manual",
                            },
                            {
                                "model_id": "fixture-capable",
                                "display_name": "Fixture capable",
                                "pricing": {"input_per_1m_usd": "3.33", "output_per_1m_usd": "4.44"},
                                "price_note": "the price was verified on 2026-12-08 and comes from provider",
                            },
                        ],
                    },
                },
                "/v1/credentials": {"provider": "openai", "handle": "opaque", "expires_at": "tomorrow"},
                "/v1/sandboxes": {"id": "branch", "revision": 2, "expires_at": "tomorrow"},
                "/v1/sandboxes/branch": {"id": "branch", "revision": 2, "expires_at": "tomorrow"},
                "/v1/live-runs": {"run_id": "run_demo"},
                "/v1/live-runs/run_demo/cost": {"model_calls": 0},
                "/v1/credentials/forget": {"forgotten": True},
                "/v1/credentials/heartbeat": {"alive": True},
            }[path]
        return httpx.Response(200, json=body)

    with httpx.Client(transport=httpx.MockTransport(backend), base_url="https://demo.test") as client:
        page = _page("render_live", client)
        page.session_state["open_live_settings"] = True
        page.run()
        assert "open_live_settings" not in page.session_state
        # The server routes the run: there is no picker, and the page says which model does what and its price.
        assert not page.selectbox
        captions = " ".join(item.value for item in page.caption)
        # The caption is the route the API returned, not names written into the page.
        assert (
            "LedgerLens routes each step to a model: Fixture light plans, rewrites policy searches, checks "
            "claims and writes the answer; Fixture capable writes the SQL. These calls use your key and count toward "
            "your run limits."
        ) in captions
        assert "Fixture light: USD 0.11 input · USD 0.22 output per million tokens" in captions
        assert "Fixture capable: USD 3.33 input · USD 4.44 output per million tokens" in captions
        assert "verified on 2026-12-08" in captions
        key_input = next(field for field in page.text_input if field.label == "Provider API key")
        assert key_input.disabled
        assert any("An active run can still use its copy" in item.value for item in page.markdown)
        assert _button(page, "Connect key").disabled
        assert "No estimated spending cap" in " ".join(item.value for item in page.caption)
        assert not any(path == "/v1/credentials" for path, _ in calls)
        page.checkbox[0].check().run()
        next(field for field in page.text_input if field.label == "Provider API key").set_value("rejected-fixture")
        _button(page, "Connect key").click().run()
        assert any("Enter the test key again" in error.value for error in page.error)
        assert page.session_state["live_drawer"]
        assert _button(page, "Send").disabled
        next(field for field in page.text_input if field.label == "Provider API key").set_value("test-only")
        _button(page, "Connect key").click().run()
        assert page.session_state.requested_answer_mode == "OpenAI"
        assert any("OpenAI key connected" in item.value for item in page.success)
        assert not _button(page, "Send").disabled
        _button(page, "Configure OpenAI").click().run()
        next(field for field in page.number_input if field.label == "Model calls").set_value(3)
        _button(page, "Save settings").click().run()
        _button(page, "Send").click().run()
        request = next(body for path, body in calls if path == "/v1/live-runs")
        # The body is built field by field and names no model: a model in the body is refused by the API.
        assert set(request) == RUN_BODY_FIELDS
        assert set(page.session_state["live_settings"]) == {"limits"}
        assert request["limits"]["max_model_calls"] == 3
        assert request["scenario_id"] == "S02"
        assert request["account_id"] == "C-0002"
        assert request["question"] == "My edited question"
        assert request["expected_revision"] == 2
        assert request["credential_handle"] == "opaque"
        assert "test-only" not in str(request)
        assert _button(page, "End session").disabled
        assert not _button(page, "Forget key").disabled
        other = _page("render_sandbox", client)
        other.session_state["visitor"] = {"id": "visitor"}
        other.session_state["live_run"] = "run_demo"
        other.run()
        assert _button(other, "End session").disabled
        assert not any(path == "/v1/sessions/current" for path, _ in calls)
        _button(page, "Cancel run").click().run()
        assert not _button(page, "End session").disabled
        assert any(item.label == "Provider-reported cost" and item.value == "Unavailable" for item in page.metric)
        _button(page, "Forget key").click().run()
        assert not page.exception
        assert "credential" not in page.session_state
        assert page.session_state.requested_answer_mode == "Scripted demo"


@pytest.mark.parametrize("origin", ["http://remote.test", "http://api:8010"])
def test_remote_plaintext_api_cannot_receive_a_key(monkeypatch, origin):
    import httpx

    from app import interactive_views

    monkeypatch.setattr(interactive_views, "offline", lambda: False)

    def no_requests(request):
        raise AssertionError(f"Unexpected request to {request.url.path}")

    with httpx.Client(transport=httpx.MockTransport(no_requests), base_url=origin) as client:
        page = _page("render_live", client)
        assert not page.exception
        assert "HTTPS" in page.error[0].value
        assert not page.text_input


def test_visitors_fork_separate_branches(tmp_path):
    api = build_wired_app(runtime_dir=tmp_path, store=FileBranchStore(tmp_path / "sandbox"))
    with TestClient(api) as first, TestClient(api) as second:
        fork_paths = []

        def record_fork(response):
            if response.request.method == "POST" and response.request.url.path == "/v1/sandboxes":
                response.read()
                fork_paths.append(f"/v1/sandboxes/{response.json()['id']}")

        for client in (first, second):
            client.event_hooks["response"].append(record_fork)
            page = _page("render_sandbox", client)
            _button(page, "Preview change").click().run()
            assert not page.exception
        assert len(fork_paths) == 2
        assert fork_paths[0] != fork_paths[1]
        assert second.get(fork_paths[0]).status_code == 404


def test_switching_cases_reuses_mutated_branches_and_clears_old_views(tmp_path):
    requests = []
    with TestClient(build_wired_app(runtime_dir=tmp_path, store=FileBranchStore(tmp_path / "sandbox"))) as client:
        client.event_hooks["request"].append(requests.append)
        page = _page("render_sandbox", client)
        assert any(button.label == "Preview change" for button in page.button)
        assert not page.metric
        next(widget for widget in page.text_input if widget.label == "Reason (optional)").input("Keep this").run()
        _button(page, "Preview change").click().run()
        assert next(widget for widget in page.text_input if widget.label == "Reason (optional)").value == "Keep this"
        _button(page, "Commit change").click().run()
        _button(page, "Show history").click().run()
        next(widget for widget in page.text_input if widget.label == "Reason (optional)").input("S01 draft").run()
        _button(page, "Preview change").click().run()
        assert len(page.json) == 3
        page.selectbox[0].select("S02").run()
        assert not page.exception
        assert "Revision 0 · S02" in page.caption[0].value
        assert not page.metric
        assert not page.json
        assert next(widget for widget in page.text_input if widget.label == "Reason (optional)").value == ""
        assert any(button.label == "Preview change" for button in page.button)
        _button(page, "Show history").click().run()
        assert page.json
        assert "Expires" in page.caption[0].value
        page.run()
        page.selectbox[0].select("S01").run()
        assert "Revision 1 · S01" in page.caption[0].value
        assert not any(button.label == "Commit change" for button in page.button)
        assert not page.json
        _button(page, "Preview change").click().run()
        page.selectbox[0].select("S04").run()
        page.selectbox[0].select("S01").run()
        assert not any(button.label == "Commit change" for button in page.button)
    assert [request.content for request in requests if request.url.path == "/v1/sandboxes"] == [
        b'{"scenario_id":"S01"}',
        b'{"scenario_id":"S02"}',
    ]
    assert sum(request.url.path == "/v1/sessions" for request in requests) == 1


def test_browsing_published_cases_does_not_allocate_private_branches(tmp_path):
    with TestClient(build_wired_app(runtime_dir=tmp_path, store=FileBranchStore(tmp_path / "sandbox"))) as client:
        requests = []
        client.event_hooks["request"].append(requests.append)
        page = _page("render_sandbox", client, case="S02")
        assert page.selectbox[0].value == "S02"
        assert "Revision 0 · S02" in page.caption[0].value
        page.query_params["case"] = "S03"
        page.run()
        assert page.selectbox[0].value == "S03"
        assert "Revision 0 · S03" in page.caption[0].value
        for case in ("S01", "S05", "S06", "S07", "S08", "S09"):
            page.selectbox[0].select(case).run()
            assert any(f"Revision 0 · {case}" in caption.value for caption in page.caption)
            assert _button(page, "Preview change")
            assert not page.error
        assert not requests


def test_accountless_case_explains_missing_transaction_without_allocating(tmp_path):
    with TestClient(build_wired_app(runtime_dir=tmp_path, store=FileBranchStore(tmp_path / "sandbox"))) as client:
        requests = []
        client.event_hooks["request"].append(requests.append)
        page = _page("render_sandbox", client, case="S04")
        assert page.selectbox[0].value == "S04"
        assert any("TX-9999" in block.value for block in page.markdown)
        assert any("absent from the ledger" in info.value for info in page.info)
        assert not any(button.label == "Preview change" for button in page.button)
        assert not page.error
        assert not requests


def test_case_limit_keeps_switching_and_ending_available(tmp_path):
    settings = Settings(runtime_dir=tmp_path, sandbox_session_branch_cap=1)
    with TestClient(build_wired_app(settings=settings, store=FileBranchStore(tmp_path / "sandbox"))) as client:
        page = _page("render_sandbox", client)
        _button(page, "Preview change").click().run()
        page.selectbox[0].select("S02").run()
        assert not page.error
        _button(page, "Show history").click().run()
        assert any("RESOURCE_LIMIT" in error.value for error in page.error)
        assert not _button(page, "End session").disabled
        assert not any(button.label == "Commit change" for button in page.button)
        page.selectbox[0].select("S01").run()
        assert "Revision 0 · S01" in page.caption[0].value
        assert not page.error


@pytest.mark.parametrize("queued_click", ["Commit change", "Preview change"])
def test_expired_case_ignores_queued_actions_and_waits_to_allocate(tmp_path, monkeypatch, queued_click):
    from ledgerlens.api import wiring

    now = datetime.now(UTC)
    monkeypatch.setattr(wiring, "_server_clock", lambda: now)
    requests = []
    with TestClient(build_wired_app(runtime_dir=tmp_path, store=FileBranchStore(tmp_path / "sandbox"))) as client:
        client.event_hooks["request"].append(requests.append)
        page = _page("render_sandbox", client)
        assert any(button.label == "Preview change" for button in page.button)
        _button(page, "Preview change").click().run()
        now += timedelta(hours=2)
        _button(page, queued_click).click().run()
        assert "Revision 0 · S01" in page.caption[0].value
        assert not page.metric
        assert not any(button.label == "Commit change" for button in page.button)
        assert "expired" in page.warning[0].value.lower()
        assert len([request for request in requests if request.url.path == "/v1/sandboxes"]) == 1
        _button(page, "Preview change").click().run()
        assert _button(page, "Commit change")
    assert len([request for request in requests if request.url.path == "/v1/sandboxes"]) == 2
    assert not any(request.url.path.endswith("/mutations") for request in requests)


@pytest.mark.parametrize(
    ("status", "code", "terminal"),
    [(404, "NOT_FOUND", True), (404, "OTHER", False), (503, "NOT_FOUND", False)],
)
def test_missing_run_unlocks_chat_only_for_a_confirmed_missing_run(status, code, terminal):
    import httpx

    def backend(request):
        assert request.url.path == "/v1/live-runs/missing"
        return httpx.Response(status, json={"code": code, "message": "Request failed."})

    with httpx.Client(transport=httpx.MockTransport(backend), base_url="https://demo.test") as client:
        page = AppTest.from_string(
            "import streamlit as st\nfrom app.interactive_views import render_live_status\n"
            "st.session_state.result = render_live_status()"
        )
        page.session_state["_visitor_http"] = client
        page.session_state["visitor"] = {"id": "visitor"}
        page.session_state["live_run"] = "missing"
        page.run()
        assert not page.exception
        assert ("live_run" not in page.session_state) == terminal
        if terminal:
            assert page.session_state.result["status"] == "unavailable"
            assert "no longer available" in page.session_state.result["error"]
            assert not _button(page, "End session").disabled
        else:
            assert page.session_state.result is None


def test_terminal_stale_credential_can_be_reconnected():
    import httpx

    def backend(request):
        if request.url.path.endswith("/cost"):
            return httpx.Response(200, json={})
        return httpx.Response(200, json={"status": "failed", "error": "the credential was revoked: forgotten"})

    with httpx.Client(transport=httpx.MockTransport(backend), base_url="https://demo.test") as client:
        page = AppTest.from_string("from app.interactive_views import render_live_status\nrender_live_status()")
        page.session_state["_visitor_http"] = client
        page.session_state["visitor"] = {"id": "visitor"}
        page.session_state["credential"] = {"handle": "stale"}
        page.session_state["live_run"] = "existing"
        page.session_state["live_run_handle"] = "stale"
        page.run()
        assert not page.exception
        assert "credential" not in page.session_state
        page.session_state["credential"] = {"handle": "replacement"}
        page.run()
        assert page.session_state["credential"]["handle"] == "replacement"


def test_scripted_page_leaves_live_api_idle(monkeypatch):
    from app import interactive_views

    def unexpected():
        raise AssertionError("The scripted page tried to open a live API session.")

    monkeypatch.setattr(interactive_views, "_http", unexpected)
    page = AppTest.from_string(
        "from app.interactive_views import render_live_settings\nassert not render_live_settings(active=False)"
    ).run()
    assert not page.exception


def test_submission_rejects_a_stale_handle_and_offers_reconnection():
    import httpx

    def backend(request):
        if request.url.path == "/v1/sandboxes":
            return httpx.Response(201, json={"id": "branch", "revision": 0})
        return httpx.Response(422, json={"code": "MODEL_NOT_ALLOWED", "message": "the credential expired"})

    with httpx.Client(transport=httpx.MockTransport(backend), base_url="https://demo.test") as client:
        page = AppTest.from_string(
            "from app.interactive_views import submit_live_question\n"
            "assert submit_live_question('S01', 'C-0412', 'Explain this refund.') is None"
        )
        page.session_state["_visitor_http"] = client
        page.session_state["credential"] = {"handle": "expired"}
        page.session_state["live_settings"] = {"limits": {}}
        page.run()
        assert not page.exception
        assert "credential" not in page.session_state
        assert page.session_state.open_live_settings


def test_completed_run_without_text_explains_how_to_continue():
    import httpx

    def backend(request):
        body = {} if request.url.path.endswith("/cost") else {"status": "completed", "answer": " "}
        return httpx.Response(200, json=body)

    with httpx.Client(transport=httpx.MockTransport(backend), base_url="https://demo.test") as client:
        page = AppTest.from_string(
            "import streamlit as st\nfrom app.interactive_views import render_live_status\n"
            "st.session_state.result = render_live_status()"
        )
        page.session_state["_visitor_http"] = client
        page.session_state["visitor"] = {"id": "visitor"}
        page.session_state["live_run"] = "empty"
        page.run()
        assert not page.exception
        assert "returned no answer" in page.session_state.result["answer"]
        assert any(page.session_state.result["answer"] in message.value for message in page.markdown)


def test_a_reload_drops_the_key_of_the_old_page(tmp_path, monkeypatch):
    """A reload gives the browser a new Streamlit session and a new API session, so the old key must not linger.

    The old page keeps the only cookie of its API session, and nothing can reach that session after the reload. The
    open page keeps its key alive past the idle time, and the key of the page that went away is dropped once that
    idle time passes without a heartbeat, long before the time to live of the credential.
    """
    from ledgerlens.byok.vault import CredentialVault

    idle_seconds = 300
    monkeypatch.setenv("LEDGERLENS_OFFLINE", "0")
    now = [datetime.now(UTC)]
    vault = CredentialVault(clock=lambda: now[0])
    api = build_wired_app(runtime_dir=tmp_path, store=FileBranchStore(tmp_path / "sandbox"), vault=vault)
    with TestClient(api, base_url="https://testserver") as old_tab:
        page = _page("render_live", old_tab)
        page.session_state["open_live_settings"] = True
        page.run()
        page.checkbox[0].check().run()
        next(field for field in page.text_input if field.label == "Provider API key").set_value("marker-key-only")
        assert ROUTE_CAPTION in " ".join(item.value for item in page.caption)
        _button(page, "Connect key").click().run()
        assert not page.exception
        assert len(vault) == 1
        # The open page beats while the visitor reads, so its key outlives the idle time.
        for _ in range(3):
            now[0] += timedelta(seconds=idle_seconds - 1)
            page.run()
        assert len(vault) == 1
        with TestClient(api, base_url="https://testserver") as new_tab:
            reloaded = _page("render_live", new_tab)
            assert not reloaded.exception
            now[0] += timedelta(seconds=idle_seconds)
            reloaded.run()
            vault.sweep()
            assert len(vault) == 0
        # The old page that comes back, a tab that slept for example, learns that its key is gone.
        page.run()
        assert "credential" not in page.session_state
