"""A visitor's OpenAI key follows the visitor through the portal and stays out of every browser surface.

The portal keeps the key in the server side `session_state` of one Streamlit session, and the API vault keeps the
secret itself. Two things must hold. Moving between views, switching the language or switching the case must not
cost the visitor the key, however long the visitor reads there. A reload or a new tab is a new session, so it
starts without a key. The key never reaches the URL or the page.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest

from app import interactive_views
from app.language import PT, SELECTOR
from ledgerlens.api import byok as byok_api
from ledgerlens.api.wiring import build_wired_app
from ledgerlens.byok.vault import DEFAULT_IDLE_SECONDS, CredentialVault
from ledgerlens.sandbox.store import FileBranchStore

APP = Path(__file__).resolve().parents[2] / "app" / "streamlit_app.py"
KEY = "navigation-marker-key-only"


def _button(page, label):
    return next(button for button in page.button if button.label == label)


def _connected_page(client):
    """Open the whole portal, accept the consent and connect the key through the visible widgets."""
    page = AppTest.from_file(str(APP), default_timeout=120)
    page.session_state["_visitor_http"] = client
    page.run()
    page.button(key="use-openai").click().run()
    page.checkbox[0].check().run()
    next(field for field in page.text_input if field.label == "Provider API key").set_value(KEY)
    _button(page, "Connect key").click().run()
    assert not page.exception, [e.value for e in page.error]
    assert "credential" in page.session_state, [error.value for error in page.error]
    return page


@pytest.fixture
def api(tmp_path, monkeypatch):
    """A real API with a vault on a clock the test moves, and the portal told the API is live."""
    monkeypatch.setenv("LEDGERLENS_OFFLINE", "1")
    monkeypatch.setattr(interactive_views, "offline", lambda: False)
    monkeypatch.setattr(byok_api, "offline", lambda: False)  # the API under test accepts keys; the page stays offline
    now = [datetime.now(UTC)]
    vault = CredentialVault(clock=lambda: now[0])
    app = build_wired_app(runtime_dir=tmp_path, store=FileBranchStore(tmp_path / "sandbox"), vault=vault)
    return app, vault, now


def test_each_portal_view_renews_the_connected_key_once_per_run(api):
    """The portal and the investigation settings share one heartbeat."""
    app, vault, now = api
    with TestClient(app, base_url="https://testserver") as browser:
        page = _connected_page(browser)
        heartbeats = []
        heartbeat_path = f"{interactive_views.CREDENTIALS}/heartbeat"

        def record_heartbeat(request):
            if request.url.path == heartbeat_path:
                heartbeats.append(request.url.path)

        browser.event_hooks["request"].append(record_heartbeat)
        counts = {}
        for view in ("explore-data", "case-simulator", "recordings", "project-details", "investigations"):
            heartbeats.clear()
            now[0] += timedelta(seconds=DEFAULT_IDLE_SECONDS - 1)
            page.button(key=f"nav-{view}").click().run()
            assert not page.exception
            assert page.query_params["view"] == view
            counts[view] = len(heartbeats)
        assert all(count == 1 for count in counts.values()), counts

        now[0] += timedelta(seconds=DEFAULT_IDLE_SECONDS)
        page.run()
        assert not page.exception
        assert "credential" not in page.session_state
        assert len(vault) == 0


def test_the_key_survives_views_language_and_case_and_outlives_the_idle_time_away_from_the_composer(api):
    """Reading Recordings or Project details for longer than the idle time must not drop the key.

    Every view renews the key. The page re-runs after each click to simulate the browser timer.
    """
    app, vault, now = api
    with TestClient(app, base_url="https://testserver") as browser:
        page = _connected_page(browser)
        assert len(vault) == 1
        handle = page.session_state["credential"]["handle"]
        for view in ("explore-data", "case-simulator", "recordings", "project-details", "investigations"):
            page.button(key=f"nav-{view}").click().run()
            assert not page.exception
            assert page.query_params["view"] == view
            assert page.session_state["credential"]["handle"] == handle
        page.segmented_control(key=SELECTOR).set_value(PT).run()
        page.button(key="nav-case-simulator").click().run()
        other_case = next(case for case in page.selectbox[0].options if case != page.selectbox[0].value)
        page.selectbox[0].set_value(other_case).run()
        assert not page.exception
        page.button(key="nav-recordings").click().run()
        for _ in range(3):
            now[0] += timedelta(seconds=DEFAULT_IDLE_SECONDS - 1)
            page.run()
            vault.sweep()
        assert len(vault) == 1
        assert page.session_state["credential"]["handle"] == handle
        page.button(key="nav-investigations").click().run()
        assert page.session_state["credential"]["handle"] == handle
        assert len(vault) == 1


def test_a_new_session_has_no_key_and_the_key_is_in_no_browser_surface(api):
    """A reload or a new tab starts without the key, and the key is nowhere the browser can read or keep it."""
    app, vault, now = api
    with TestClient(app, base_url="https://testserver") as old_tab:
        page = _connected_page(old_tab)
        for view in ("recordings", "project-details", "investigations"):
            page.button(key=f"nav-{view}").click().run()
            assert KEY not in repr(dict(page.query_params))
            assert KEY not in repr(page.main)
            assert KEY not in repr(page.session_state["credential"])
        with TestClient(app, base_url="https://testserver") as new_tab:
            reloaded = AppTest.from_file(str(APP), default_timeout=120)
            reloaded.session_state["_visitor_http"] = new_tab
            reloaded.run()
            assert "credential" not in reloaded.session_state
            assert reloaded.query_params.get("view") == "investigations"
            assert KEY not in repr(reloaded.main)
            assert any(button.key == "use-openai" for button in reloaded.button)
