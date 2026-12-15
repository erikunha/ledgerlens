"""Drive the review panel against a separate PostgreSQL database."""

import json
from functools import partial
from pathlib import Path

import pytest

from ledgerlens.classic_store import DATABASE_ENV as CLASSIC_DATABASE_ENV
from ledgerlens.multiagent import service as review_service
from ledgerlens.multiagent.policy_backend import POLICY_DSN_ENV
from ledgerlens.multiagent.profile import bundled_resource, load_profile
from ledgerlens.multiagent.runtime_db import AUDIT_DATABASE_URL, DATABASE_URL, connect_runtime
from ledgerlens.multiagent.service import ACTIVE, REVIEWER, CaseMismatch, InvestigationService, Principal
from ledgerlens.multiagent.state import Notice
from ledgerlens.multiagent.workbench import open_workbench

AppTest = pytest.importorskip("streamlit.testing.v1").AppTest
APP = Path(__file__).resolve().parents[2] / "app" / "langgraph_review.py"
PUBLIC_APP = APP.with_name("streamlit_app.py")
ACTOR = Principal("offline-demo", "C-0412", REVIEWER)
PENDING_CASE = "EC-11"
SAME_ACCOUNT_CASE = "EC-01"
THREAD = "panel-review-test"
REVIEW_VIEW = "langgraph-review"
REVIEW_NAV = f"nav-{REVIEW_VIEW}"
LABELS = json.loads(bundled_resource("review_panel.json").read_text(encoding="utf-8"))
START_LABEL = LABELS["start"]
REVIEW_CONTROLS = {LABELS[action] for action in ("start", "resume", "approve", "reject", "refresh")}
# The first portal visit can build the full sample in a fresh PostgreSQL database.
COLD_DATABASE_TIMEOUT = 120


@pytest.fixture
def local_review(monkeypatch):
    from streamlit import config

    monkeypatch.setenv("LEDGERLENS_OFFLINE", "1")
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
        page.query_params.update(params)
        page.run(timeout=COLD_DATABASE_TIMEOUT)
        assert not page.exception and not page.error
        return page

    return open_panel


def test_local_portal_visits_each_public_view_and_returns_to_the_same_review(pg_store, panel):
    service = InvestigationService(pg_store, partial(open_workbench, load_profile()))
    review = service.start(ACTOR, THREAD, case_id=PENDING_CASE, case_bound=True)
    events = service.events(ACTOR, THREAD)

    page = panel()
    assert page.title[0].value == "Investigations"
    page.selectbox(key="account").set_value("M-03").run()
    assert page.button(key=REVIEW_NAV).label == LABELS["navigation"]
    page.query_params.update(caso=PENDING_CASE, thread=THREAD)
    page.button(key=REVIEW_NAV).click().run()
    assert page.text[0].value == review["proposal"]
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
    assert away.text[0].value == review["proposal"]
    reopened = panel(**review_url)
    assert reopened.text[0].value == review["proposal"]
    assert service.events(ACTOR, THREAD) == events


@pytest.mark.parametrize("legacy_url", [{"caso": SAME_ACCOUNT_CASE}, {"thread": THREAD}], ids=["case", "thread"])
def test_legacy_review_link_opens_review_with_either_parameter(panel, legacy_url):
    page = panel(**legacy_url)
    assert page.title[0].value == LABELS["title"]
    assert page.query_params["view"] == REVIEW_VIEW
    assert page.query_params["caso"] == legacy_url.get("caso", PENDING_CASE)
    if "thread" in legacy_url:
        assert page.query_params["thread"] == THREAD
    else:
        assert page.query_params["thread"].startswith("demo-")


def test_switching_review_case_renews_thread_and_preserves_other_parameters(panel):
    page = panel(view=REVIEW_VIEW, caso=PENDING_CASE, thread=THREAD, case="S01", marker=["first", "second"])
    page.selectbox[0].set_value(SAME_ACCOUNT_CASE).run()
    assert not page.exception and not page.error
    thread = page.query_params["thread"]
    assert thread.startswith("demo-")
    params = {"view": REVIEW_VIEW, "caso": SAME_ACCOUNT_CASE, "thread": thread,
              "case": "S01", "marker": ["first", "second"]}
    assert page.query_params == params
    assert panel(**params).selectbox[0].value == SAME_ACCOUNT_CASE


def test_public_entrypoint_does_not_accept_review_url(pg_template, local_review, monkeypatch, request):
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
    page.query_params.update(view=REVIEW_VIEW, caso=PENDING_CASE, thread=THREAD)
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
    for key in (DATABASE_URL, POLICY_DSN_ENV, AUDIT_DATABASE_URL):
        monkeypatch.setenv(key, "host=127.0.0.1")
    if setting == "server.address":
        local_review.set_option(setting, value)
    else:
        monkeypatch.setenv(setting, value)
    monkeypatch.setattr(review_service, "InvestigationService", _reject_service_access)

    page = AppTest.from_file(str(APP), default_timeout=30)
    page.query_params.update(view=REVIEW_VIEW, caso=PENDING_CASE, thread=THREAD)
    page.run()
    assert not page.exception
    assert "loopback" in page.error[0].value
    assert page.button(key=REVIEW_NAV).proto.type == "primary"
    assert not page.selectbox
    assert not REVIEW_CONTROLS.intersection(button.label for button in page.button)


def test_panel_resumes_interrupted_running_case(pg_store, panel):
    service = InvestigationService(pg_store, partial(open_workbench, load_profile()))

    def disconnect(event):
        if event["event"] == Notice.DELEGATED:
            raise ConnectionError("interrupted after delegation")

    with pytest.raises(ConnectionError, match="interrupted after delegation"):
        service.start(ACTOR, THREAD, case_id=PENDING_CASE, request_id="another-client", on_event=disconnect)
    running = service.inspect(ACTOR, THREAD)
    assert running["status"] == ACTIVE
    with connect_runtime(pg_store) as db:
        assert db.execute("SELECT 1 FROM checkpoints WHERE thread_id=%s", (running["run_id"],)).fetchone()

    page = panel(caso=PENDING_CASE, thread=THREAD)
    page.button(key="resume").click().run()

    assert not page.exception and not page.warning and not page.error
    assert page.query_params["thread"] == THREAD
    restored = service.inspect(ACTOR, THREAD)
    assert restored["run_id"] == running["run_id"]
    assert (restored["status"], restored["revision"]) == (Notice.WAITING, 1)
    assert page.text[0].value == restored["proposal"]
    assert service.start(ACTOR, THREAD, case_id=PENDING_CASE, case_bound=True) == restored
    with connect_runtime(pg_store) as db:
        assert db.execute("SELECT run FROM investigation").fetchall() == [{"run": running["run_id"]}]


def test_panel_blocks_a_thread_linked_to_another_case(pg_store, panel):
    profile = load_profile()
    assert profile.cases[SAME_ACCOUNT_CASE].account_id == profile.cases[PENDING_CASE].account_id == ACTOR.account_id
    service = InvestigationService(pg_store, partial(open_workbench, profile))
    valid = panel(caso=PENDING_CASE, thread=THREAD)
    assert REVIEW_CONTROLS.intersection(button.label for button in valid.button) == {START_LABEL}
    next(button for button in valid.button if button.label == START_LABEL).click().run()
    pending = service.inspect(ACTOR, THREAD)
    assert pending["status"] == Notice.WAITING
    events = service.events(ACTOR, THREAD)

    assert valid.text[0].value == pending["proposal"]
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
