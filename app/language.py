"""Resolve language per session and localize native Streamlit controls."""

from pathlib import Path

EN = "en"
PT = "pt-BR"
LANGUAGE = "lang"
SELECTOR = "portal_language"
OPTIONS = {EN: "EN", PT: "PT"}


# Only the trusted local script and a fixed locale flag enter the HTML.
_NATIVE_CONTROLS = Path(__file__).with_name("native_controls.js").read_text(encoding="utf-8")
_CONTROL_LABELS = "<script>" + _NATIVE_CONTROLS + "\nlocalizeControls(true);</script>"
_RESET_LABELS = "<script>" + _NATIVE_CONTROLS + "\nlocalizeControls(false);</script>"


def language() -> str:
    import streamlit as st

    value = st.query_params.get(LANGUAGE, EN)
    return value if value in OPTIONS else EN


def is_pt() -> bool:
    return language() == PT


def tr(en: str, pt: str) -> str:
    return pt if is_pt() else en


def _set_language():
    import streamlit as st

    selected = st.session_state[SELECTOR]
    if selected in OPTIONS:
        st.query_params[LANGUAGE] = selected


def language_selector():
    import streamlit as st

    current = language()
    if st.session_state.get(SELECTOR) != current:
        st.session_state[SELECTOR] = current
    st.html(_CONTROL_LABELS if current == PT else _RESET_LABELS, unsafe_allow_javascript=True)
    st.segmented_control(
        "Language / Idioma",
        options=list(OPTIONS),
        format_func=OPTIONS.__getitem__,
        key=SELECTOR,
        label_visibility="collapsed",
        on_change=_set_language,
    )


def localized_key(key: str) -> str:
    """Resend the selected ID when its display label changes language."""
    import streamlit as st

    locales = st.session_state.setdefault("portal_option_locales", {})
    current = language()
    if locales.get(key, current) != current and key in st.session_state:
        # Streamlit otherwise keeps the old formatted label in the closed selector.
        st.session_state[key] = st.session_state[key]
    locales[key] = current
    return key


def localized_tabs(key: str, labels: list[str]):
    """Keep the selected section when its translated label or record count changes."""
    import streamlit as st

    previous_key = f"{key}_labels"
    previous = st.session_state.get(previous_key, [])
    current = st.session_state.get(key)
    if current in previous and current not in labels:
        index = previous.index(current)
        st.session_state[key] = labels[index] if index < len(labels) else labels[0]
    st.session_state[previous_key] = labels
    return st.tabs(labels, key=key, on_change="rerun")
