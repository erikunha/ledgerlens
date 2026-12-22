"""Resolve language for each Streamlit session without sharing preferences between visitors."""

EN = "en"
PT = "pt-BR"
LANGUAGE = "lang"
SELECTOR = "portal_language"
OPTIONS = {EN: "EN", PT: "PT"}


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
