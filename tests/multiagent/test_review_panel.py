"""Drive the review panel against a separate PostgreSQL database."""

from functools import partial
from pathlib import Path

import pytest

from app.case_review import THREAD_KEY
from app.review_views import CATALOGS
from ledgerlens.classic_store import DATABASE_ENV as CLASSIC_DATABASE_ENV
from ledgerlens.multiagent import service as review_service
from ledgerlens.multiagent.policy_backend import POLICY_DSN_ENV
from ledgerlens.multiagent.profile import load_profile
from ledgerlens.multiagent.runtime_db import AUDIT_DATABASE_URL, DATABASE_URL, RuntimeSchemaUnavailable, connect_runtime
from ledgerlens.multiagent.service import ACTIVE, REVIEWER, CaseMismatch, InvestigationService, Principal
from ledgerlens.multiagent.state import COMPLETED, WITH_PENDING, Notice, Reason
from ledgerlens.multiagent.workbench import open_workbench

AppTest = pytest.importorskip("streamlit.testing.v1").AppTest
APP = Path(__file__).resolve().parents[2] / "app" / "case_review.py"
PUBLIC_APP = APP.with_name("streamlit_app.py")
ACTOR = Principal("offline-demo", "C-0412", REVIEWER)
PENDING_CASE = "EC-11"
SAME_ACCOUNT_CASE = "EC-01"
THREAD = "panel-review-test"
REVIEW_VIEW = "review-cases"
# Links in the delivered report use the old id. They must keep opening the same view.
LEGACY_REVIEW_VIEW = "langgraph-review"
REVIEW_NAV = f"nav-{REVIEW_VIEW}"
LABELS = CATALOGS["en"]
REVIEW_CONTROLS = {LABELS[action] for action in ("resume", "approve", "reject", "refresh")}
# The first portal visit can build the full sample in a fresh PostgreSQL database.
COLD_DATABASE_TIMEOUT = 120


@pytest.fixture
def local_review(monkeypatch):
    from streamlit import config

    monkeypatch.setenv("LEDGERLENS_OFFLINE", "1")
    monkeypatch.delenv("LEDGERLENS_LOCAL_REVIEW", raising=False)
    option = "server.address"
    original = config.get_option(option)
    config.set_option(option, "127.0.0.1")
    try:
        yield config
    finally:
        config.set_option(option, original)


@pytest.fixture
def panel(pg_store, local_review, monkeypatch):
    monkeypatch.setenv(AUDIT_DATABASE_URL, pg_store)

    def open_panel(**params):
        page = AppTest.from_file(str(APP), default_timeout=30)
        # The thread is held by the session, never by the address: seed a session that already holds it.
        thread = params.pop("thread", None)
        if thread:
            page.session_state[THREAD_KEY] = params.get("caso", PENDING_CASE), thread
        page.query_params.update(params)
        page.run(timeout=COLD_DATABASE_TIMEOUT)
        assert not page.exception and not page.error
        return page

    return open_panel


def _original(page):
    toggle = next(widget for widget in page.toggle if widget.key.startswith("original-"))
    if not toggle.value:
        toggle.set_value(True).run()
    assert not page.exception
    return page.text[-1].value


def test_local_portal_visits_each_public_view_and_returns_to_the_same_review(pg_store, panel):
    service = InvestigationService(pg_store, partial(open_workbench, load_profile()))
    review = service.start(ACTOR, THREAD, case_id=PENDING_CASE, case_bound=True)
    events = service.events(ACTOR, THREAD)

    page = panel()
    assert page.title[0].value == "Investigations"
    page.selectbox(key="account").set_value("M-03").run()
    assert page.button(key=REVIEW_NAV).label == LABELS["navigation"]
    page.query_params.update(caso=PENDING_CASE)
    page.session_state[THREAD_KEY] = PENDING_CASE, THREAD
    page.button(key=REVIEW_NAV).click().run()
    assert _original(page) == review["proposal"]
    assert page.button(key=REVIEW_NAV).proto.type == "primary"

    review_url = dict(page.query_params)
    pages = {
        "explore-data": "Explore data",
        "recordings": "Recordings",
        "case-simulator": "Case simulator",
        "project-details": "Project details",
        "investigations": "Investigations",
    }
    for slug, title in pages.items():
        page.button(key=f"nav-{slug}").click().run()
        assert not page.exception
        assert page.query_params == {**review_url, "view": slug}
        assert page.title[0].value == title
        assert page.button(key=f"nav-{slug}").proto.type == "primary"
        assert page.get("link_button")[0].proto.label == "GitHub"
    assert page.selectbox(key="account").value == "M-03"

    # Reload and history expose the URL as the input to a new script run.
    away = panel(**page.query_params)
    assert away.title[0].value == "Investigations"
    away.query_params.update(review_url)
    away.run()
    assert away.query_params == review_url
    assert _original(away) == review["proposal"]
    reopened = panel(**review_url)
    assert _original(reopened) == review["proposal"]
    assert service.events(ACTOR, THREAD) == events


@pytest.mark.parametrize("legacy_url", [{"caso": SAME_ACCOUNT_CASE}, {"thread": THREAD}], ids=["case", "thread"])
def test_legacy_review_link_opens_review_with_either_parameter(panel, legacy_url):
    page = AppTest.from_file(str(APP), default_timeout=30)
    page.query_params.update(legacy_url)
    page.run(timeout=COLD_DATABASE_TIMEOUT)
    assert not page.exception and not page.error
    assert page.title[0].value == LABELS["title"]
    assert page.query_params["view"] == REVIEW_VIEW
    assert page.query_params["caso"] == legacy_url.get("caso", PENDING_CASE)
    assert "thread" not in page.query_params
    assert page.session_state[THREAD_KEY][1].startswith("demo-")


@pytest.mark.parametrize("view", [REVIEW_VIEW, LEGACY_REVIEW_VIEW])
def test_review_view_id_and_its_legacy_alias_open_the_same_view(panel, view):
    page = panel(view=view, caso=PENDING_CASE, thread=THREAD)
    assert page.title[0].value == LABELS["title"]
    assert page.query_params["view"] == REVIEW_VIEW
    assert page.button(key=REVIEW_NAV).proto.type == "primary"
    assert "nav-" + LEGACY_REVIEW_VIEW not in [button.key for button in page.button]


@pytest.fixture
def started(monkeypatch):
    """Record every investigation the panel starts, so a test can prove a rerun did not start another."""
    calls = []
    original = InvestigationService.start

    def counting(instance, actor, thread, **kwargs):
        calls.append((thread, kwargs.get("case_id")))
        return original(instance, actor, thread, **kwargs)

    monkeypatch.setattr(InvestigationService, "start", counting)
    return calls


def test_opening_the_review_runs_the_first_case_without_a_start_button(pg_store, panel, started):
    page = panel(view=REVIEW_VIEW)
    assert "start" not in [button.key for button in page.button]
    thread = page.session_state[THREAD_KEY][1]
    assert "thread" not in page.query_params
    assert page.query_params["caso"] == PENDING_CASE
    assert started == [(thread, PENDING_CASE)]
    service = InvestigationService(pg_store, partial(open_workbench, load_profile()))
    assert service.inspect(ACTOR, thread)["status"] == Notice.WAITING
    assert page.button(key="approve").label == LABELS["approve"]


def test_switching_case_runs_it_without_a_click(pg_store, panel, started):
    page = panel(view=REVIEW_VIEW, caso=PENDING_CASE)
    first = page.session_state[THREAD_KEY][1]
    page.selectbox[0].set_value(SAME_ACCOUNT_CASE).run()
    assert not page.exception and not page.error
    second = page.session_state[THREAD_KEY][1]
    assert second != first
    assert started == [(first, PENDING_CASE), (second, SAME_ACCOUNT_CASE)]
    service = InvestigationService(pg_store, partial(open_workbench, load_profile()))
    assert service.inspect(ACTOR, second)["status"] == COMPLETED
    assert "start" not in [button.key for button in page.button]


def test_decision_clicks_reuse_the_thread_of_the_session(pg_store, panel, started):
    page = panel(view=REVIEW_VIEW, caso=PENDING_CASE, thread=THREAD)
    assert started == [(THREAD, PENDING_CASE)]
    page.button(key="approve").click().run()
    page.button(key="cancel").click().run()
    page.button(key="refresh").click().run()
    assert not page.exception and not page.error
    assert started == [(THREAD, PENDING_CASE)]
    assert page.session_state[THREAD_KEY] == (PENDING_CASE, THREAD)


def test_reload_with_an_old_thread_link_starts_a_new_run_and_shows_pending(pg_store, panel, started):
    """A reload is a new session. It ignores a thread param from an old link, drops it and runs the case again."""
    service = InvestigationService(pg_store, partial(open_workbench, load_profile()))
    service.start(ACTOR, THREAD, case_id=PENDING_CASE, case_bound=True)
    first = service.inspect(ACTOR, THREAD)
    service.review(ACTOR, THREAD, first["interrupt_id"], first["revision"], "reject")
    decided = service.inspect(ACTOR, THREAD)

    page = AppTest.from_file(str(APP), default_timeout=30)
    page.query_params.update(view=REVIEW_VIEW, caso=PENDING_CASE, thread=THREAD)
    page.run(timeout=COLD_DATABASE_TIMEOUT)

    assert not page.exception and not page.error
    assert "thread" not in page.query_params
    assert page.query_params["caso"] == PENDING_CASE
    fresh = page.session_state[THREAD_KEY][1]
    assert fresh != THREAD
    # The first start is the test's own seed. The reload adds exactly one run, on a new thread.
    assert started == [(THREAD, PENDING_CASE), (fresh, PENDING_CASE)]
    assert {"approve", "reject", "edit"} <= {button.key for button in page.button}
    assert service.inspect(ACTOR, THREAD) == decided


def test_switching_review_case_renews_thread_and_preserves_other_parameters(panel):
    page = panel(view=REVIEW_VIEW, caso=PENDING_CASE, thread=THREAD, case="S01", marker=["first", "second"])
    page.selectbox[0].set_value(SAME_ACCOUNT_CASE).run()
    assert not page.exception and not page.error
    assert page.session_state[THREAD_KEY][1].startswith("demo-")
    assert page.session_state[THREAD_KEY][1] != THREAD
    params = {
        "view": REVIEW_VIEW,
        "caso": SAME_ACCOUNT_CASE,
        "case": "S01",
        "marker": ["first", "second"],
    }
    assert page.query_params == params
    assert panel(**params).selectbox[0].value == SAME_ACCOUNT_CASE


@pytest.mark.parametrize("view", [REVIEW_VIEW, LEGACY_REVIEW_VIEW])
def test_public_entrypoint_does_not_accept_review_url(pg_template, local_review, monkeypatch, request, view):
    # Populate the public portal caches before pg_store switches to a fresh database.
    base_database, _ = pg_template
    monkeypatch.setenv(CLASSIC_DATABASE_ENV, base_database)
    first_page = AppTest.from_file(str(PUBLIC_APP), default_timeout=30).run()
    assert not first_page.exception
    assert first_page.selectbox(key="account").value == ACTOR.account_id

    pg_store = request.getfixturevalue("pg_store")
    monkeypatch.setenv(AUDIT_DATABASE_URL, pg_store)
    monkeypatch.setattr(review_service, "InvestigationService", _reject_service_access)
    page = AppTest.from_file(str(PUBLIC_APP), default_timeout=30)
    page.query_params.update(view=view, caso=PENDING_CASE, thread=THREAD)
    page.run(timeout=COLD_DATABASE_TIMEOUT)

    assert not page.exception
    assert page.title[0].value == "Investigations"
    assert page.query_params == {"view": "investigations", "caso": PENDING_CASE, "thread": THREAD}
    assert REVIEW_NAV not in [button.key for button in page.button]
    assert not REVIEW_CONTROLS.intersection(button.label for button in page.button)

    page.button(key="nav-explore-data").click().run()
    assert not page.exception
    assert page.title[0].value == "Explore data"
    assert not page.dataframe[0].value.empty


def _reject_service_access(*args, **kwargs):
    pytest.fail("review reached the database service")


@pytest.mark.parametrize(
    ("setting", "value"),
    [
        ("server.address", "0.0.0.0"),
        ("LEDGERLENS_OFFLINE", "0"),
        (DATABASE_URL, "host=remote.invalid"),
        (POLICY_DSN_ENV, "host=remote.invalid"),
        (AUDIT_DATABASE_URL, "host=localhost hostaddr=192.0.2.1"),
    ],
)
def test_review_checks_local_guards_before_exposing_controls(local_review, monkeypatch, setting, value):
    _assert_local_guard_blocks(local_review, monkeypatch, setting, value)


def _assert_local_guard_blocks(local_review, monkeypatch, setting, value):
    for key in (DATABASE_URL, POLICY_DSN_ENV, AUDIT_DATABASE_URL):
        monkeypatch.setenv(key, "host=127.0.0.1")
    if setting == "server.address":
        local_review.set_option(setting, value)
    else:
        monkeypatch.setenv(setting, value)
    monkeypatch.setattr(review_service, "InvestigationService", _reject_service_access)

    page = AppTest.from_file(str(APP), default_timeout=30)
    page.query_params.update(view=REVIEW_VIEW, caso=PENDING_CASE)
    page.session_state[THREAD_KEY] = PENDING_CASE, THREAD
    page.run()
    assert not page.exception
    assert "loopback" in page.error[0].value
    assert page.button(key=REVIEW_NAV).proto.type == "primary"
    assert not page.selectbox
    assert not REVIEW_CONTROLS.intersection(button.label for button in page.button)


def test_optional_local_review_starts_a_missing_review_without_a_button(local_review, monkeypatch):
    starts = []

    def missing_review(instance, actor, thread, *, case_id):
        assert actor == ACTOR
        assert thread == THREAD
        assert case_id == PENDING_CASE
        raise review_service.NotFound()

    def record_start(instance, actor, thread, **kwargs):
        starts.append((actor, thread, kwargs["case_id"], kwargs["case_bound"]))

    monkeypatch.setenv("LEDGERLENS_OFFLINE", "0")
    monkeypatch.setenv("LEDGERLENS_LOCAL_REVIEW", "1")
    for key in (DATABASE_URL, POLICY_DSN_ENV, AUDIT_DATABASE_URL):
        monkeypatch.setenv(key, "host=127.0.0.1")
    monkeypatch.setattr(InvestigationService, "inspect", missing_review)
    monkeypatch.setattr(InvestigationService, "start", record_start)
    page = AppTest.from_file(str(APP), default_timeout=30)
    page.query_params.update(view=REVIEW_VIEW, caso=PENDING_CASE)
    page.session_state[THREAD_KEY] = PENDING_CASE, THREAD
    page.run()
    assert not page.error and not page.exception
    assert "start" not in [button.key for button in page.button]
    # The stub persists nothing, so the rerun after the start must not start again.
    assert starts == [(ACTOR, THREAD, PENDING_CASE, True)]


def test_optional_local_review_starts_scripted_case(pg_store, panel, monkeypatch):
    monkeypatch.setenv("LEDGERLENS_OFFLINE", "0")
    monkeypatch.setenv("LEDGERLENS_LOCAL_REVIEW", "1")
    page = panel(caso=PENDING_CASE, thread=THREAD, view=REVIEW_VIEW)
    assert not page.error and not page.exception
    assert page.button(key="approve").label == LABELS["approve"]


@pytest.mark.parametrize(
    ("setting", "value"),
    [
        ("server.address", "0.0.0.0"),
        (DATABASE_URL, "host=remote.invalid"),
        (POLICY_DSN_ENV, "host=remote.invalid"),
        (AUDIT_DATABASE_URL, "host=localhost hostaddr=192.0.2.1"),
        ("LEDGERLENS_LOCAL_REVIEW", "0"),
    ],
)
def test_optional_local_review_checks_guards(local_review, monkeypatch, setting, value):
    monkeypatch.setenv("LEDGERLENS_OFFLINE", "0")
    monkeypatch.setenv("LEDGERLENS_LOCAL_REVIEW", "1")
    _assert_local_guard_blocks(local_review, monkeypatch, setting, value)


def test_optional_local_review_does_not_enable_public_review(local_review, monkeypatch):
    from app import case_review

    monkeypatch.setenv("LEDGERLENS_OFFLINE", "0")
    monkeypatch.setenv("LEDGERLENS_LOCAL_REVIEW", "1")
    monkeypatch.setenv("LEDGERLENS_PUBLIC_REVIEW", "1")
    monkeypatch.setenv(DATABASE_URL, "host=127.0.0.1")
    monkeypatch.setenv(POLICY_DSN_ENV, "host=localhost")
    monkeypatch.setenv(AUDIT_DATABASE_URL, "host=127.0.0.1")
    monkeypatch.setattr(case_review, "InvestigationService", _reject_service_access)
    page = AppTest.from_file(str(PUBLIC_APP), default_timeout=30)
    page.query_params.update(view=REVIEW_VIEW, caso=PENDING_CASE)
    page.session_state[THREAD_KEY] = PENDING_CASE, THREAD
    page.run()
    assert not page.exception
    assert "Review is unavailable" in page.error[0].value
    assert not page.selectbox
    assert not REVIEW_CONTROLS.intersection(button.label for button in page.button)


@pytest.mark.parametrize("locale", ["en", "pt-BR"])
@pytest.mark.parametrize("stop_at", [Notice.START, Notice.DELEGATED])
def test_panel_resumes_interrupted_running_case(pg_store, panel, locale, stop_at):
    service = InvestigationService(pg_store, partial(open_workbench, load_profile()))

    def disconnect(event):
        if event["event"] == stop_at:
            raise ConnectionError("interrupted")

    with pytest.raises(ConnectionError, match="interrupted"):
        service.start(ACTOR, THREAD, case_id=PENDING_CASE, request_id="another-client", on_event=disconnect)
    running = service.inspect(ACTOR, THREAD)
    assert running["status"] == ACTIVE
    with connect_runtime(pg_store) as db:
        checkpoint = db.execute("SELECT 1 FROM checkpoints WHERE thread_id=%s", (running["run_id"],)).fetchone()
        assert bool(checkpoint) == (stop_at == Notice.DELEGATED)

    page = panel(caso=PENDING_CASE, thread=THREAD, lang=locale)
    if stop_at == Notice.START:
        message = _right_column(page)
        assert "checkpoint" not in message and "ponto salvo" not in message
        assert page.button(key="resume").label in message
        assert page.button(key="refresh").label in message
    page.button(key="resume").click().run()

    assert not page.exception and not page.warning and not page.error
    assert page.session_state[THREAD_KEY][1] == THREAD
    restored = service.inspect(ACTOR, THREAD)
    assert restored["run_id"] == running["run_id"]
    assert (restored["status"], restored["revision"]) == (Notice.WAITING, 1)
    assert _original(page) == restored["proposal"]
    assert service.start(ACTOR, THREAD, case_id=PENDING_CASE, case_bound=True) == restored
    with connect_runtime(pg_store) as db:
        assert db.execute("SELECT run FROM investigation").fetchall() == [{"run": running["run_id"]}]


def test_panel_blocks_a_thread_linked_to_another_case(pg_store, panel):
    profile = load_profile()
    assert profile.cases[SAME_ACCOUNT_CASE].account_id == profile.cases[PENDING_CASE].account_id == ACTOR.account_id
    service = InvestigationService(pg_store, partial(open_workbench, profile))
    valid = panel(caso=PENDING_CASE, thread=THREAD)
    assert "start" not in [button.key for button in valid.button]
    pending = service.inspect(ACTOR, THREAD)
    assert pending["status"] == Notice.WAITING
    events = service.events(ACTOR, THREAD)

    assert _original(valid) == pending["proposal"]
    assert LABELS["approve"] in [button.label for button in valid.button]
    mismatch = panel(caso=SAME_ACCOUNT_CASE, thread=THREAD)
    assert not REVIEW_CONTROLS.intersection(button.label for button in mismatch.button)
    assert mismatch.warning and not mismatch.text and not mismatch.dataframe
    assert profile.cases[SAME_ACCOUNT_CASE].question not in [item.value for item in mismatch.markdown]
    with pytest.raises(CaseMismatch):
        service.start(ACTOR, THREAD, case_id=SAME_ACCOUNT_CASE, case_bound=True)
    assert service.inspect(ACTOR, THREAD) == pending
    assert service.events(ACTOR, THREAD) == events
    with connect_runtime(pg_store) as db:
        assert db.execute("SELECT run FROM decision").fetchall() == []


def _pending_review(pg_store, panel, locale="en"):
    service = InvestigationService(pg_store, partial(open_workbench, load_profile()))
    page = panel(caso=PENDING_CASE, thread=THREAD, lang=locale)
    assert not page.exception and not page.error
    pending = service.inspect(ACTOR, THREAD)
    assert pending["status"] == Notice.WAITING
    return service, page, pending


def _decisions(pg_store, run_id):
    with connect_runtime(pg_store) as db:
        return db.execute(
            "SELECT revision, action, edited_text FROM decision WHERE run=%s ORDER BY revision", (run_id,)
        ).fetchall()


def _assert_agents(page):
    html = " ".join(element.proto.body.lower() for element in page.get("html"))
    assert "supervisor" in html
    assert "investigador" in html or "investigator" in html
    assert "auditor" in html


@pytest.mark.parametrize("action", ["approve", "reject"])
@pytest.mark.parametrize("locale", ["en", "pt-BR"])
def test_panel_decision_requires_confirmation_and_persists_once(pg_store, panel, locale, action):
    service, page, pending = _pending_review(pg_store, panel, locale)
    content = [element.proto.body for element in page.get("html")]
    state = next(i for i, body in enumerate(content) if CATALOGS[locale]["waiting"] in body)
    rail = next(i for i, body in enumerate(content) if '<section class="ll-flow"' in body)
    assert state < rail
    original_events = service.events(ACTOR, THREAD)
    _assert_agents(page)
    page.button(key=action).click().run()
    assert not page.exception and not page.error
    assert service.inspect(ACTOR, THREAD) == pending
    assert service.events(ACTOR, THREAD) == original_events
    assert _decisions(pg_store, pending["run_id"]) == []

    page.button(key=f"confirm_{action}").click().run()
    assert not page.exception and not page.error
    final = service.inspect(ACTOR, THREAD)
    assert final["run_id"] == pending["run_id"]
    assert final["revision"] == pending["revision"]
    assert final["status"] == WITH_PENDING
    if action == "approve":
        assert final["result"] is not None
    else:
        assert final["result"] is None
        assert Reason.REJECTED in final["pending"]
    decisions = [{"revision": pending["revision"], "action": action, "edited_text": None}]
    assert _decisions(pg_store, pending["run_id"]) == decisions
    assert [e["event"] for e in service.events(ACTOR, THREAD)].count(Notice.REVIEWED) == 1
    assert "confirm_approve" not in [button.key for button in page.button]
    assert "confirm_reject" not in [button.key for button in page.button]
    page.run()
    assert service.inspect(ACTOR, THREAD) == final
    assert _decisions(pg_store, pending["run_id"]) == decisions
    _assert_agents(page)


@pytest.mark.parametrize("action", ["approve", "reject", "edit"])
@pytest.mark.parametrize("locale", ["en", "pt-BR"])
def test_panel_decision_can_be_cancelled_without_persisting(pg_store, panel, locale, action):
    service, page, pending = _pending_review(pg_store, panel, locale)
    events = service.events(ACTOR, THREAD)
    page.button(key=action).click().run()
    page.button(key="cancel").click().run()
    assert not page.exception and not page.error
    assert service.inspect(ACTOR, THREAD) == pending
    assert service.events(ACTOR, THREAD) == events
    assert _decisions(pg_store, pending["run_id"]) == []
    assert {"approve", "reject", "edit"}.issubset(button.key for button in page.button)
    assert f"confirm_{action}" not in [button.key for button in page.button]


@pytest.mark.parametrize("locale", ["en", "pt-BR"])
def test_panel_edit_requires_confirmation_and_reaudits(pg_store, panel, locale):
    service, page, pending = _pending_review(pg_store, panel, locale)
    edited_text = "Efetuei o estorno."
    page.button(key="edit").click().run()
    page.button(key="confirm_edit").click().run()
    controls = list(page.main)
    assert controls.index(page.warning[-1]) < controls.index(page.button(key="confirm_edit"))
    unchanged = page.warning[-1].value
    page.text_area(key="edited_text").set_value("  ").run()
    page.button(key="confirm_edit").click().run()
    assert page.warning[-1].value != unchanged
    page.text_area(key="edited_text").set_value(edited_text).run()
    assert service.inspect(ACTOR, THREAD) == pending
    assert _decisions(pg_store, pending["run_id"]) == []
    page.button(key="confirm_edit").click().run()
    assert not page.exception and not page.error

    edited = service.inspect(ACTOR, THREAD)
    assert edited["run_id"] == pending["run_id"]
    assert edited["revision"] == pending["revision"] + 1
    assert edited["interrupt_id"] != pending["interrupt_id"]
    assert edited["proposal_digest"] != pending["proposal_digest"]
    assert edited["status"] == Notice.WAITING
    controls = list(page.main)
    preview = next(item for item in page.get("html") if edited_text in item.proto.body)
    assert controls.index(preview) < controls.index(page.button(key="approve"))
    assert _original(page) == edited["proposal"]
    events = service.events(ACTOR, THREAD)
    revised_events = [e["event"] for e in events if e["revision"] == edited["revision"]]
    assert revised_events.index(Notice.DELEGATED) < revised_events.index(Notice.AUDITED)
    assert Notice.WAITING in revised_events
    assert _decisions(pg_store, pending["run_id"]) == [
        {"revision": pending["revision"], "action": "edit", "edited_text": edited_text}
    ]
    assert {"approve", "reject", "edit"}.issubset(button.key for button in page.button)


def test_new_investigation_reveals_the_top_once_after_approval(pg_store, panel):
    _, page, _ = _pending_review(pg_store, panel)
    page.button(key="approve").click().run()
    page.button(key="confirm_approve").click().run()
    assert not any("scrollTo(" in item.proto.body for item in page.get("html"))
    page.button(key="new_review").click().run()
    assert not page.exception and page.button(key="approve")
    assert sum("scrollTo(" in item.proto.body for item in page.get("html")) == 1
    page.button(key="refresh").click().run()
    assert not any("scrollTo(" in item.proto.body for item in page.get("html"))
    page.run()
    assert not any("scrollTo(" in item.proto.body for item in page.get("html"))


def test_panel_automatic_case_completion_offers_new_review(pg_store, panel):
    service = InvestigationService(pg_store, partial(open_workbench, load_profile()))
    page = panel(caso=SAME_ACCOUNT_CASE, thread=THREAD)
    assert not page.exception and not page.error
    completed = service.inspect(ACTOR, THREAD)
    assert completed["status"] == COMPLETED
    assert completed["result"] is not None
    assert _original(page) == completed["result"]["answer"]
    _assert_agents(page)
    assert not {"approve", "reject", "edit"}.intersection(button.key for button in page.button)
    assert _decisions(pg_store, completed["run_id"]) == []
    page.button(key="new_review").click().run()
    assert not page.exception and not page.error
    assert page.session_state[THREAD_KEY][1] != THREAD
    assert "start" not in [button.key for button in page.button]
    assert service.inspect(ACTOR, page.session_state[THREAD_KEY][1])["status"] == COMPLETED
    assert service.inspect(ACTOR, THREAD) == completed


@pytest.mark.parametrize("locale", ["en", "pt-BR"])
def test_panel_decision_cannot_confirm_a_newer_revision(pg_store, panel, locale):
    service, page, pending = _pending_review(pg_store, panel, locale)
    page.button(key="approve").click().run()
    edited = service.review(ACTOR, THREAD, pending["interrupt_id"], pending["revision"], "edit", "Efetuei o estorno.")
    assert edited["status"] == Notice.WAITING
    assert edited["revision"] == pending["revision"] + 1
    events = service.events(ACTOR, THREAD)
    page.button(key="confirm_approve").click().run()
    assert page.button(key="refresh").label in page.warning[-1].value
    assert not page.exception and not page.error
    assert service.inspect(ACTOR, THREAD) == edited
    assert service.events(ACTOR, THREAD) == events
    assert _decisions(pg_store, pending["run_id"]) == [
        {"revision": pending["revision"], "action": "edit", "edited_text": "Efetuei o estorno."}
    ]
    assert "confirm_approve" not in [button.key for button in page.button]


_DECISION_BUTTONS = {"approve", "reject", "edit", "cancel", "confirm_approve", "confirm_reject", "confirm_edit"}


def test_panel_discards_unconfirmed_receipt_when_review_is_missing(monkeypatch):
    from app.case_review import UNCONFIRMED

    def missing_review(*args, **kwargs):
        raise review_service.NotFound()

    monkeypatch.setenv(DATABASE_URL, "host=127.0.0.1")
    monkeypatch.setattr(InvestigationService, "inspect", missing_review)
    monkeypatch.setattr(InvestigationService, "start", lambda *args, **kwargs: None)
    page = AppTest.from_string("""
import streamlit as st
from app.case_review import _investigation
from ledgerlens.multiagent.profile import load_profile

_investigation(load_profile(), "EC-11", "panel-review-test", st.empty(), "offline-demo", st.empty())
""")
    page.session_state[UNCONFIRMED] = {THREAD: (("old-run", "old-interrupt", 1), ("reject", None))}
    page.run()

    assert not page.exception
    assert not page.session_state[UNCONFIRMED]
    assert "start" not in [button.key for button in page.button]
    assert not _DECISION_BUTTONS.intersection(button.key for button in page.button)
    assert "retry_decision" not in [button.key for button in page.button]


@pytest.mark.parametrize("committed", [False, True], ids=["before_commit", "after_commit"])
def test_panel_receipt_recovers_failed_submission_without_duplicate_decisions(pg_store, panel, monkeypatch, committed):
    service, page, pending = _pending_review(pg_store, panel)
    review = InvestigationService.review
    submissions = []

    def lose_connection(instance, *args, **kwargs):
        submissions.append(args)
        if len(submissions) == 1:
            if committed:
                review(instance, *args, **kwargs)
            raise ConnectionError("conexão perdida")
        return review(instance, *args, **kwargs)

    monkeypatch.setattr(InvestigationService, "review", lose_connection)
    page.button(key="reject").click().run()
    page.button(key="confirm_reject").click().run()
    assert not page.exception
    assert not _DECISION_BUTTONS.intersection(button.key for button in page.button)
    assert len(submissions) == 1
    decisions = [{"revision": pending["revision"], "action": "reject", "edited_text": None}]
    assert _decisions(pg_store, pending["run_id"]) == (decisions if committed else [])
    original_events = service.events(ACTOR, THREAD)

    page.button(key="check_receipt").click().run()
    assert not page.exception and not page.error
    assert not _DECISION_BUTTONS.intersection(button.key for button in page.button)
    assert len(submissions) == 1
    assert service.events(ACTOR, THREAD) == original_events
    assert _decisions(pg_store, pending["run_id"]) == (decisions if committed else [])
    if committed:
        assert "retry_decision" not in [button.key for button in page.button]
        assert "new_review" in [button.key for button in page.button]
    else:
        page.button(key="retry_decision").click().run()
        assert not page.exception and not page.error
        assert len(submissions) == 2
        assert submissions[0] == submissions[1]
    assert service.inspect(ACTOR, THREAD)["status"] == WITH_PENDING
    assert _decisions(pg_store, pending["run_id"]) == decisions
    assert [event["event"] for event in service.events(ACTOR, THREAD)].count(Notice.REVIEWED) == 1


@pytest.mark.parametrize(
    ("failure", "recovery"),
    [
        (ConnectionError("conexão perdida"), "retry"),
        (review_service.Conflict("versao_das_fontes_incompativel"), "new_review"),
    ],
    ids=["read_failure", "source_change"],
)
def test_panel_read_failure_or_source_change_cannot_confirm_stale_selection(
    pg_store, panel, monkeypatch, failure, recovery
):
    service, page, pending = _pending_review(pg_store, panel)
    events = service.events(ACTOR, THREAD)
    page.button(key="approve").click().run()
    assert "confirm_approve" in [button.key for button in page.button]

    def fail(*args, **kwargs):
        raise failure

    with monkeypatch.context() as interrupted:
        interrupted.setattr(InvestigationService, "inspect", fail)
        page.run()
        assert not page.exception
        assert recovery in [button.key for button in page.button]
        assert not _DECISION_BUTTONS.intersection(button.key for button in page.button)

    page.button(key=recovery).click().run()
    assert not page.exception and not page.error
    assert "confirm_approve" not in [button.key for button in page.button]
    assert service.inspect(ACTOR, THREAD) == pending
    assert service.events(ACTOR, THREAD) == events
    assert _decisions(pg_store, pending["run_id"]) == []


def test_switch_language_keeps_revision_and_draft(pg_store, panel):
    from app.language import EN, PT, SELECTOR

    service, page, pending = _pending_review(pg_store, panel)
    events = service.events(ACTOR, THREAD)
    assert page.title[0].value == "Review findings"
    assert "BRL 17.48" in " ".join(item.proto.body for item in page.get("html"))
    page.button(key="edit").click().run()
    page.text_area(key="edited_text").set_value("EUR 100").run()
    page.segmented_control(key=SELECTOR).set_value(PT).run()
    assert page.title[0].value == "Revisão do parecer"
    assert "R$ 17,48" in " ".join(item.proto.body for item in page.get("html"))
    assert page.text_area(key="edited_text").value == "EUR 100"
    page.segmented_control(key=SELECTOR).set_value(EN).run()
    assert page.session_state[THREAD_KEY][1] == THREAD
    assert page.text_area(key="edited_text").value == "EUR 100"
    assert service.inspect(ACTOR, THREAD) == pending
    assert service.events(ACTOR, THREAD) == events
    assert not _decisions(pg_store, pending["run_id"])


def test_public_review_separates_visitors_even_with_same_url(pg_store, local_review, monkeypatch):
    from ledgerlens.observability import public_trace

    reports = []
    monkeypatch.setattr(public_trace, "queue_review", lambda **metrics: reports.append(metrics))
    monkeypatch.setenv("LEDGERLENS_PUBLIC_REVIEW", "1")
    monkeypatch.setenv(AUDIT_DATABASE_URL, pg_store)

    def open_visitor():
        page = AppTest.from_file(str(PUBLIC_APP), default_timeout=30)
        page.query_params.update(view=REVIEW_VIEW, caso=PENDING_CASE)
        page.session_state[THREAD_KEY] = PENDING_CASE, THREAD
        page.run()
        assert not page.exception and not page.error
        return page

    first = open_visitor()
    assert first.button(key="approve").label == "Approve verified findings"
    # The second visitor shares the URL, not the review: the run is theirs, started on their own open.
    second = open_visitor()
    assert second.button(key="approve").label == "Approve verified findings"
    second.button(key="reject").click().run()
    second.button(key="confirm_reject").click().run()
    assert not second.exception and not second.error
    assert second.button(key="new_review")
    first.run()
    assert first.button(key="approve")
    assert _original(first)
    assert [report["waiting_for_review"] for report in reports] == [True, True, False]
    assert all(report["succeeded"] for report in reports)


def test_unavailable_schema_keeps_review_read_only(pg_store, local_review, monkeypatch):
    def missing_schema(*args, **kwargs):
        raise RuntimeSchemaUnavailable("schema_operacional_indisponivel")

    monkeypatch.setattr(InvestigationService, "inspect", missing_schema)
    monkeypatch.setenv(AUDIT_DATABASE_URL, pg_store)
    page = AppTest.from_file(str(APP), default_timeout=30)
    page.query_params.update(view=REVIEW_VIEW, caso=PENDING_CASE)
    page.session_state[THREAD_KEY] = PENDING_CASE, THREAD
    page.run()
    assert not page.exception
    assert page.button(key="retry")
    assert not any(button.label in REVIEW_CONTROLS for button in page.button)


def test_reload_recovers_recorded_edit_without_duplicate_decision(pg_store, panel):
    from psycopg import errors

    service, _, pending = _pending_review(pg_store, panel)
    edit = "Please check the reference rate."
    with connect_runtime(pg_store) as db:
        db.execute(f"""
            CREATE FUNCTION stop_projection() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                IF NEW.revision=2 AND NEW.notice='{Notice.WAITING.value}' THEN
                    RAISE EXCEPTION 'interrupted_write';
                END IF;
                RETURN NEW;
            END;
            $$;
        """)
        db.execute(
            "CREATE TRIGGER stop_projection BEFORE INSERT ON progress FOR EACH ROW EXECUTE FUNCTION stop_projection()"
        )
    with pytest.raises(errors.RaiseException, match="interrupted_write"):
        service.review(ACTOR, THREAD, pending["interrupt_id"], 1, "edit", edit)
    with connect_runtime(pg_store) as db:
        db.execute("DROP TRIGGER stop_projection ON progress")
    page = panel(caso=PENDING_CASE, thread=THREAD)
    assert not _DECISION_BUTTONS.intersection(button.key for button in page.button)
    page.button(key="retry_decision").click().run()
    assert not page.exception and not page.error
    assert service.inspect(ACTOR, THREAD)["revision"] == 2
    assert _decisions(pg_store, pending["run_id"]) == [{"revision": 1, "action": "edit", "edited_text": edit}]


@pytest.mark.parametrize("complete", [False, True])
def test_panel_rejects_current_profile_for_old_evidence(pg_store, panel, monkeypatch, complete):
    from dataclasses import replace

    import ledgerlens.multiagent.profile as profiles

    service, page, pending = _pending_review(pg_store, panel)
    if complete:
        service.review(ACTOR, THREAD, pending["interrupt_id"], 1, "approve")
    changed = replace(load_profile(), identity="revised-profile")
    monkeypatch.setattr(profiles, "load_profile", lambda: changed)
    page.run()
    assert not page.exception
    assert LABELS["source_change"] in [item.value for item in page.warning]
    assert not _DECISION_BUTTONS.intersection(button.key for button in page.button)
    assert "17.48" not in " ".join(element.proto.body for element in page.get("html"))


def _right_column(page):
    """The review column as the reviewer reads it: every html block, expander title and caption of the verdict."""
    return " ".join(element.proto.body for element in page.get("html"))


@pytest.mark.parametrize("locale", ["en", "pt-BR"])
@pytest.mark.parametrize("edit", [False, True])
def test_right_column_after_approval_shows_the_published_answer_and_a_neutral_open_part(pg_store, panel, locale, edit):
    labels = CATALOGS[locale]
    service, page, pending = _pending_review(pg_store, panel, locale)
    before = _right_column(page)
    assert labels["missing_title"] in before and labels["pending"] in before
    assert labels["published"] not in before

    if edit:
        page.button(key="edit").click().run()
        page.text_area(key="edited_text").set_value(pending["proposal"] + "\nEfetuei o estorno.").run()
        page.button(key="confirm_edit").click().run()
        assert service.inspect(ACTOR, THREAD)["revision"] == pending["revision"] + 1

    page.button(key="approve").click().run()
    page.button(key="confirm_approve").click().run()
    assert not page.exception and not page.error

    final = service.inspect(ACTOR, THREAD)
    after = _right_column(page)
    blocks = [element.proto.body for element in page.get("html")]
    published = next(body for body in blocks if labels["published"] in body)
    assert final["status"] == WITH_PENDING and "reembolsado" in published
    if edit:
        assert "Efetuei o estorno." not in published
        assert "as submitted" not in published and "como foram enviadas" not in published, published
    answer_lines = final["result"]["answer"].splitlines()
    unproven = [line for line in answer_lines if line.startswith(("Informação pendente: ", "Missing information: "))]
    assert unproven and all(line.partition(": ")[2] not in published for line in unproven)
    # Only validated content is published: the unproven part is not copied into the block.
    assert labels["missing_title"] not in after
    open_part = next(body for body in blocks if labels["left_pending"] in body)
    date = "2026-10-20" if locale == "en" else "20/10/2026"
    explanation = labels["missing_body"].format(date=date)
    assert explanation in open_part and after.count(explanation) == 1
    assert explanation not in published
    if locale == "en":
        assert "Portuguese" in published
    assert labels["reasons"][Reason.SOURCE_GAP] in open_part
    # The open part is information, not a review alert: it does not use the alert style of the pending state.
    assert "ll-note" not in open_part and "ll-note" not in published
    assert labels["left_pending"] not in published
    assert f"<strong>{labels['pending']}</strong>" not in after
    assert "approve" not in {button.key for button in page.button}


@pytest.mark.parametrize("locale", ["en", "pt-BR"])
def test_right_column_after_rejection_says_nothing_was_published(pg_store, panel, locale):
    labels = CATALOGS[locale]
    service, page, pending = _pending_review(pg_store, panel, locale)
    page.button(key="reject").click().run()
    page.button(key="confirm_reject").click().run()
    assert not page.exception and not page.error
    assert service.inspect(ACTOR, THREAD)["result"] is None

    after = _right_column(page)
    assert labels["rejected_none"] in after
    assert labels["published"] not in after
    assert labels["left_pending"] not in after
    assert "<table" not in after
    assert labels["missing_title"] not in after


@pytest.mark.parametrize("locale", ["en", "pt-BR"])
def test_right_column_after_edit_shows_the_edited_text_and_its_reaudit(pg_store, panel, locale):
    labels = CATALOGS[locale]
    service, page, pending = _pending_review(pg_store, panel, locale)
    edited_text = "Efetuei o estorno."
    page.button(key="edit").click().run()
    page.text_area(key="edited_text").set_value(edited_text).run()
    page.button(key="confirm_edit").click().run()
    assert not page.exception and not page.error
    edited = service.inspect(ACTOR, THREAD)
    assert edited["revision"] == pending["revision"] + 1

    blocks = [element.proto.body for element in page.get("html")]
    assert any(edited_text in body for body in blocks)
    reaudit = next(body for body in blocks if labels["reaudit"] in body)
    assert all(labels["reasons"][code] in reaudit for code in edited["pending"])
    assert labels["published"] not in " ".join(blocks)


@pytest.mark.parametrize("public", [True, False])
def test_review_trace_follows_actions_only(local_review, monkeypatch, public):
    from langsmith.utils import tracing_is_enabled

    from ledgerlens.observability import public_trace

    reports = []
    state = {}

    def inspect(*args, **kwargs):
        if not state:
            raise review_service.NotFound()
        return state

    def start(*args, on_event, **kwargs):
        if public:
            assert not tracing_is_enabled()
        if not state:
            state.update(run_id="private-run", revision=1, pending=[], status=ACTIVE)
            raise ConnectionError("private-connection")
        on_event({"revision": 1, "event": Notice.WAITING})
        state.update(status=Notice.WAITING, interrupt_id="private-interrupt")
        return state

    def reject(*args, **kwargs):
        state.update(status=WITH_PENDING, pending=[Reason.REJECTED])
        return state

    monkeypatch.setenv(DATABASE_URL, "host=127.0.0.1")
    monkeypatch.setattr(public_trace, "queue_review", lambda **metrics: reports.append(metrics), raising=False)
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setattr(InvestigationService, "inspect", inspect)
    monkeypatch.setattr(InvestigationService, "events", lambda *args, **kwargs: [])
    monkeypatch.setattr(InvestigationService, "review_context", lambda *args: None)
    monkeypatch.setattr(InvestigationService, "start", start)
    monkeypatch.setattr(InvestigationService, "review", reject)
    page = AppTest.from_string(
        f"""
from app.case_review import render_review
render_review(public={public})
""",
        default_timeout=30,
    )
    page.run()
    assert not page.exception and len(reports) == int(public)
    page.button(key="retry").click().run()
    page.button(key="resume").click().run()
    page.button(key="reject").click().run()
    assert not page.exception
    assert len(reports) == 2 * int(public)
    page.button(key="confirm_reject").click().run()
    page.run()
    assert not page.exception and page.button(key="new_review")
    assert len(reports) == 3 * int(public)
    if public:
        assert [(r["succeeded"], r["event_count"], r["waiting_for_review"]) for r in reports] == [
            (False, 0, False),
            (True, 1, True),
            (True, 0, False),
        ]


@pytest.mark.parametrize("locale", ["en", "pt-BR"])
def test_published_citations_keep_the_numbers_seen_before_approval(monkeypatch, locale):
    from app import case_review as panel

    labels = CATALOGS[locale]
    monkeypatch.setattr(panel, "language", lambda: locale)
    blocks = []
    monkeypatch.setattr(panel.st, "html", blocks.append)
    refs = ["api:transaction:TX-2048", "calc:payment_refund_difference:TX-2048", "fx:unavailable:EUR:BRL:2026-10-20"]
    answer = f"Reembolso. [{refs[0]}]\nDiferença. [{refs[1]}]\nCotação. [{refs[2]}]"
    before = panel.review_record(answer, refs, labels=labels)
    view = {
        "status": WITH_PENDING,
        "revision": 1,
        "pending": [Reason.SOURCE_GAP],
        "result": {"answer": answer, "evidence": [{"id": ref} for ref in reversed(refs)]},
    }
    for _ in range(2):
        blocks.clear()
        panel._review_content(view, [{"revision": 1, "event": Notice.REVIEWED}], None)
        published = next(body for body in blocks if labels["published"] in body)
        assert before in published
        assert panel._references(view) == refs
        if locale == "en":
            assert 'lang="pt-BR"' in published


@pytest.mark.parametrize("locale", ["en", "pt-BR"])
def test_review_combines_the_missing_rate_and_its_consequence(monkeypatch, locale):
    from app import case_review as panel

    labels = CATALOGS[locale]
    monkeypatch.setattr(panel, "language", lambda: locale)
    blocks = []
    monkeypatch.setattr(panel.st, "html", blocks.append)
    refs = ["api:transaction:TX-2048", "calc:payment_refund_difference:TX-2048", "fx:unavailable:EUR:BRL:2026-10-20"]
    facts = panel.review_facts(load_profile(), PENDING_CASE, refs, language=locale)
    view = {"revision": 1, "status": Notice.WAITING, "interrupt_id": "i", "pending": [Reason.SOURCE_GAP, Reason.INTENT]}
    panel._review_content(view, [], facts)
    alerts = [body for body in blocks if 'class="ll-note ' in body]
    assert len(alerts) == 1
    assert labels["missing_body"].format(date=facts["refunded_on"]) in alerts[0]
    view.update(status=WITH_PENDING, pending=[Reason.REJECTED])
    blocks.clear()
    panel._review_content(view, [], facts)
    assert len(blocks) == 1
    assert labels["rejected_none"] in blocks[0]


@pytest.mark.parametrize("facts", [None, {}])
def test_refund_preview_returns_false_without_facts(facts):
    from app.case_review import _refund_preview

    view = {"revision": 1, "pending": [Reason.SOURCE_GAP]}
    assert _refund_preview(view, facts) is False


@pytest.mark.parametrize("locale", ["en", "pt-BR"])
def test_confirmation_shows_the_verified_refund_and_what_remains_open(monkeypatch, locale):
    from app import case_review as panel

    labels = CATALOGS[locale]
    monkeypatch.setattr(panel, "language", lambda: locale)
    refs = ["api:transaction:TX-2048", "calc:payment_refund_difference:TX-2048", "fx:unavailable:EUR:BRL:2026-10-20"]
    facts = panel.review_facts(load_profile(), PENDING_CASE, refs, language=locale)
    view = {"run_id": THREAD, "revision": 1, "interrupt_id": "i", "pending": [Reason.SOURCE_GAP, Reason.INTENT]}
    monkeypatch.setattr(panel.st, "session_state", {panel.PICK: (panel._identity(view), panel.APPROVE)})
    blocks = []
    monkeypatch.setattr(panel.st, "html", blocks.append)
    panel._decision(view, facts=facts)
    confirmation = " ".join(blocks)
    assert labels["summary"].format(**facts) in confirmation
    assert labels["missing_body"].format(date=facts["refunded_on"]) in confirmation
    view["pending"].append(Reason.NUMBER)
    blocks.clear()
    panel._decision(view, facts=facts)
    assert facts["gap"] not in " ".join(blocks)
