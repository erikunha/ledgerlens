"""Check localized labels against the values sent to the API."""

import pytest
from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest

from ledgerlens.api.wiring import build_wired_app
from ledgerlens.sandbox.mutation import KIND_DEADLINE, KIND_DUPLICATE, KIND_FX_ADJUSTMENT, KIND_NOTE
from ledgerlens.sandbox.store import FileBranchStore
from tests.app.test_interactive_views import _button, _page


@pytest.mark.parametrize(
    ("locale", "title", "case", "change", "preview"),
    [
        ("en", "Case simulator", "Published case", "Change", "Preview change"),
        ("pt-BR", "Simulador de casos", "Caso publicado", "Alteração", "Pré-visualizar alteração"),
    ],
)
def test_simulator_language(locale, title, case, change, preview):
    page = AppTest.from_string("from app.interactive_views import render_sandbox\nrender_sandbox()")
    page.query_params["lang"] = locale
    page.run()
    assert not page.exception
    assert page.title[0].value == title
    assert page.selectbox[0].label == case
    assert page.selectbox[0].value == "S01"
    assert page.selectbox[1].label == change
    assert page.selectbox[1].value == KIND_FX_ADJUSTMENT
    assert any(button.label == preview for button in page.button)


@pytest.mark.parametrize(
    ("locale", "expected"),
    [
        ("en", "Live investigations are disabled in offline mode."),
        ("pt-BR", "Investigações ao vivo estão desativadas no modo offline."),
    ],
)
def test_offline_live_language(monkeypatch, locale, expected):
    from app import interactive_views

    monkeypatch.setattr(interactive_views, "offline", lambda: True)
    page = AppTest.from_string(
        "from app.interactive_views import render_live_settings\nrender_live_settings(configure=True)"
    )
    page.query_params["lang"] = locale
    page.run()
    assert not page.exception
    assert expected in page.info[0].value


def test_portuguese_preview_prioritizes_localized_amounts(tmp_path):
    with TestClient(build_wired_app(runtime_dir=tmp_path, store=FileBranchStore(tmp_path / "sandbox"))) as client:
        page = _page("render_sandbox", client)
        page.query_params["lang"] = "pt-BR"
        page.run()
        assert any("Nenhuma alteração" in item.value for item in page.info)
        _button(page, "Pré-visualizar alteração").click().run()
        assert [(item.label, item.value) for item in page.metric] == [
            ("Reembolso atual", "BRL 549,31"),
            ("Reembolso proposto", "BRL 541,25"),
        ]
        technical = next(item for item in page.expander if item.label == "Detalhes técnicos")
        assert technical.proto.expanded
        items = list(page.main)
        assert items.index(_button(page, "Confirmar alteração")) < items.index(technical)
        assert page.json
        assert _button(page, "Confirmar alteração").proto.type == "primary"


@pytest.mark.parametrize(
    ("locale", "preview", "commit", "rate", "deadline", "fx_message", "deadline_message"),
    [
        (
            "en",
            "Preview change",
            "Commit change",
            "Exchange rate",
            "New deadline",
            "Enter an exchange rate greater than zero.",
            "Choose a deadline on or after the day the chargeback was opened.",
        ),
        (
            "pt-BR",
            "Pré-visualizar alteração",
            "Confirmar alteração",
            "Taxa de câmbio",
            "Novo prazo",
            "Informe uma taxa de câmbio maior que zero.",
            "Escolha um prazo a partir da data de abertura da contestação.",
        ),
    ],
)
@pytest.mark.parametrize("scenario", ["S01", "S03"])
def test_invalid_preview_blocks_commit_until_corrected(
    tmp_path, locale, scenario, preview, commit, rate, deadline, fx_message, deadline_message
):
    import json
    from datetime import date

    from ledgerlens.sandbox.mutation import KIND_DEADLINE

    with TestClient(build_wired_app(runtime_dir=tmp_path, store=FileBranchStore(tmp_path / "sandbox"))) as client:
        page = _page("render_sandbox", client, case=scenario)
        page.query_params["lang"] = locale
        page.run()
        if scenario == "S01":
            next(field for field in page.text_input if field.label == rate).input("0")
            expected = fx_message
        else:
            page.selectbox[1].select(KIND_DEADLINE).run()
            next(field for field in page.date_input if field.label == deadline).set_value(date(2026, 10, 1))
            expected = deadline_message
        _button(page, preview).click().run()
        assert not page.exception
        assert json.loads(page.json[0].value)["valid"] is False
        assert _button(page, commit).disabled
        assert [item.value for item in page.error] == [expected]
        assert not any(metric.label in ("Proposed refund", "Reembolso proposto") for metric in page.metric)
        assert any(col.error and _button(col, commit) for col in page.columns)
        if scenario == "S01":
            next(field for field in page.text_input if field.label == rate).input("5.41250000")
        else:
            next(field for field in page.date_input if field.label == deadline).set_value(date(2026, 11, 20))
        page.run()
        assert not any(button.label == commit for button in page.button)
        _button(page, preview).click().run()
        assert json.loads(page.json[0].value)["valid"] is True
        assert not _button(page, commit).disabled
        assert not page.error


def test_portuguese_invalid_exchange_rate_offers_correction(tmp_path):
    with TestClient(build_wired_app(runtime_dir=tmp_path, store=FileBranchStore(tmp_path / "sandbox"))) as client:
        page = _page("render_sandbox", client)
        page.query_params["lang"] = "pt-BR"
        page.run()
        next(field for field in page.text_input if field.label == "Taxa de câmbio").input("invalid")
        _button(page, "Pré-visualizar alteração").click().run()
        assert any("Confira o valor decimal" in item.value for item in page.error)
        assert not any(button.label == "Confirmar alteração" for button in page.button)


@pytest.mark.parametrize(
    ("locale", "preview_button", "commit_button", "changes_button", "available", "unavailable"),
    [
        ("en", "Preview change", "Commit change", "Show changes", "Available", "Upstream service unavailable"),
        (
            "pt-BR",
            "Pré-visualizar alteração",
            "Confirmar alteração",
            "Mostrar alterações",
            "Disponível",
            "Serviço de origem indisponível",
        ),
    ],
)
def test_outage_preview_and_inspection_show_human_values(
    tmp_path, locale, preview_button, commit_button, changes_button, available, unavailable
):
    import json

    from ledgerlens.sandbox.mutation import KIND_FX_OUTAGE

    with TestClient(build_wired_app(runtime_dir=tmp_path, store=FileBranchStore(tmp_path / "sandbox"))) as client:
        page = _page("render_sandbox", client)
        page.query_params["lang"] = locale
        page.run()
        page.selectbox[1].select(KIND_FX_OUTAGE).run()
        _button(page, preview_button).click().run()
        assert available in [item.value for item in page.metric]
        assert unavailable in [item.value for item in page.metric]
        assert "UPSTREAM_UNAVAILABLE" in str(json.loads(page.json[0].value))
        _button(page, commit_button).click().run()
        assert any(col.success for col in page.columns)
        _button(page, changes_button).click().run()
        assert available in page.dataframe[0].value.to_string()
        assert unavailable in page.dataframe[0].value.to_string()


@pytest.mark.parametrize(
    ("locale", "preview", "commit", "summary", "columns", "technical"),
    [
        (
            "en",
            "Preview change",
            "Commit change",
            "Duplicate charge",
            ["Record", "Field", "After"],
            "Technical details",
        ),
        (
            "pt-BR",
            "Pré-visualizar alteração",
            "Confirmar alteração",
            "Cobrança duplicada",
            ["Registro", "Campo", "Depois"],
            "Detalhes técnicos",
        ),
    ],
)
def test_duplicate_preview_compacts_changes(tmp_path, locale, preview, commit, summary, columns, technical):
    import json

    from ledgerlens.sandbox.mutation import KIND_DUPLICATE

    with TestClient(build_wired_app(runtime_dir=tmp_path, store=FileBranchStore(tmp_path / "sandbox"))) as client:
        page = _page("render_sandbox", client, case="S02")
        page.query_params["lang"] = locale
        page.run()
        page.selectbox[1].select(KIND_DUPLICATE).run()
        _button(page, preview).click().run()
        assert not page.exception
        assert json.loads(page.json[0].value)["valid"] is True
        assert [metric.label for metric in page.metric] == [summary]
        assert len(page.dataframe) == 1
        assert list(page.dataframe[0].value.columns) == columns
        assert len(page.dataframe[0].value) == len(json.loads(page.json[0].value)["diff"])
        assert _button(page, commit).disabled is False
        assert next(item for item in page.expander if item.label == technical).proto.expanded


@pytest.mark.parametrize(
    "locale, preview, commit",
    [
        ("en", "Preview change", "Commit change"),
        ("pt-BR", "Pré-visualizar alteração", "Confirmar alteração"),
    ],
)
@pytest.mark.parametrize(
    "scenario, kind, widget, field, message_en, message_pt",
    [
        (
            "S01",
            KIND_FX_ADJUSTMENT,
            "text_input",
            ("Refund", "Reembolso"),
            "Enter the refund identifier.",
            "Informe o identificador do reembolso.",
        ),
        (
            "S02",
            KIND_DUPLICATE,
            "text_input",
            ("Transaction", "Transação"),
            "Enter the transaction identifier.",
            "Informe o identificador da transação.",
        ),
        (
            "S03",
            KIND_DEADLINE,
            "text_input",
            ("Chargeback", "Contestação"),
            "Enter the chargeback identifier.",
            "Informe o identificador da contestação.",
        ),
        (
            "S02",
            KIND_NOTE,
            "text_input",
            ("Record", "Registro"),
            "Enter the record identifier.",
            "Informe o identificador do registro.",
        ),
        ("S02", KIND_NOTE, "text_area", ("Note", "Nota"), "Enter the note text.", "Informe o texto da nota."),
    ],
)
def test_blank_required_mutation_field_offers_contextual_correction(
    tmp_path, locale, preview, commit, scenario, kind, widget, field, message_en, message_pt
):
    with TestClient(build_wired_app(runtime_dir=tmp_path, store=FileBranchStore(tmp_path / "sandbox"))) as client:
        page = _page("render_sandbox", client, case=scenario)
        page.query_params["lang"] = locale
        page.run()
        page.selectbox[1].select(kind).run()
        if kind == KIND_NOTE and widget == "text_input":
            page.text_area[0].input("Example note")
        lang_index = 0 if locale == "en" else 1
        next(item for item in getattr(page, widget) if item.label == field[lang_index]).input("")
        requests = []
        client.event_hooks["request"].append(requests.append)
        _button(page, preview).click().run()
        assert not page.exception
        assert [item.value for item in page.error] == [message_en if locale == "en" else message_pt]
        assert not any(button.label == commit for button in page.button)
        assert not any(request.method == "POST" for request in requests)


@pytest.mark.parametrize(
    ("locale", "history", "event", "undone"),
    [
        ("en", "Show history", "Exchange rate adjusted", "No"),
        ("pt-BR", "Mostrar histórico", "Taxa de câmbio ajustada", "Não"),
    ],
)
def test_history_translates_event_type_and_undo_flag(tmp_path, locale, history, event, undone):
    import json

    with TestClient(build_wired_app(runtime_dir=tmp_path, store=FileBranchStore(tmp_path / "sandbox"))) as client:
        page = _page("render_sandbox", client)
        _button(page, "Preview change").click().run()
        _button(page, "Commit change").click().run()
        page.query_params["lang"] = locale
        page.run()
        _button(page, history).click().run()
        assert not page.exception
        displayed = page.dataframe[0].value.iloc[0].tolist()
        assert event in displayed
        assert undone in displayed
        original = json.loads(page.json[-1].value)["events"][0]
        assert original["event_type"] == "sandbox.refund.fx_adjusted"
        assert original["undone"] is False


@pytest.mark.parametrize(
    ("locale", "expected"),
    [("en", "Cancellation requested."), ("pt-BR", "Cancelamento solicitado.")],
)
def test_pending_cancellation_has_distinct_feedback(monkeypatch, locale, expected):
    from app import interactive_views

    monkeypatch.setattr(interactive_views, "_read_run", lambda _: {"status": "cancelling", "cancel_requested": True})
    page = AppTest.from_string(
        "import streamlit as st\nfrom app.interactive_views import _run_result\n"
        "st.session_state.live_run = 'run'\n_run_result()"
    )
    page.query_params["lang"] = locale
    page.run()
    assert not page.exception
    assert any(expected in item.value for item in page.info)
    assert page.button[1].disabled


@pytest.mark.parametrize("locale, button", [("en", "Show ledger"), ("pt-BR", "Mostrar razão")])
def test_account_inspection_formats_the_original_ledger(tmp_path, locale, button):
    with TestClient(build_wired_app(runtime_dir=tmp_path, store=FileBranchStore(tmp_path / "sandbox"))) as client:
        page = _page("render_sandbox", client)
        page.query_params["lang"] = locale
        page.run()
        _button(page, button).click().run()
        assert not page.exception and not page.error
        assert page.json
        frame = page.dataframe[0].value
        assert any("BRL " in str(value) for value in frame.to_numpy().flat)


@pytest.mark.parametrize("locale, expected", [("en", "2026-12-21 17:00 UTC"), ("pt-BR", "21/12/2026 17:00 UTC")])
def test_expiry_is_readable_in_both_languages(locale, expected):
    page = AppTest.from_string("""
import streamlit as st
from app.interactive_views import _display_time
st.caption(_display_time("2026-12-21T14:00:00.788030-03:00"))
""")
    page.query_params["lang"] = locale
    page.run()
    assert not page.exception and page.caption[0].value == expected


@pytest.mark.parametrize(
    ("locale", "button", "code", "message"),
    [
        (
            "en",
            "Preview change",
            "SESSION_REQUIRED",
            "Your session is no longer valid. Preview the change again to start a new session.",
        ),
        (
            "pt-BR",
            "Pré-visualizar alteração",
            "SESSION_REQUIRED",
            "Sua sessão não é mais válida. Pré-visualize a alteração novamente para iniciar uma nova sessão.",
        ),
        (
            "en",
            "Preview change",
            "BRANCH_EXPIRED",
            "The private copy expired. Return to the published case and preview the change again.",
        ),
        (
            "pt-BR",
            "Pré-visualizar alteração",
            "BRANCH_EXPIRED",
            "A cópia privada expirou. Volte ao caso publicado e pré-visualize a alteração novamente.",
        ),
    ],
)
def test_failed_preview_offers_localized_recovery(tmp_path, monkeypatch, locale, button, code, message):
    from datetime import UTC, datetime, timedelta

    from ledgerlens.api import wiring

    now = datetime.now(UTC)
    monkeypatch.setattr(wiring, "_server_clock", lambda: now)

    def expire_during_preview(request):
        nonlocal now
        if request.url.path.endswith("/mutations/preview"):
            if code == "SESSION_REQUIRED":
                request.headers.pop("cookie", None)
            else:
                now += timedelta(hours=2)

    with TestClient(build_wired_app(runtime_dir=tmp_path, store=FileBranchStore(tmp_path / "sandbox"))) as client:
        page = _page("render_sandbox", client)
        page.query_params["lang"] = locale
        page.run()
        client.event_hooks["request"].append(expire_during_preview)
        _button(page, button).click().run()
        assert not page.exception
        assert [item.value for item in page.error] == [message]
        assert any(code in item.value for item in page.caption)
        assert any(col.error and _button(col, button) for col in page.columns)


def test_completed_run_without_text_explains_how_to_continue():
    import httpx

    def backend(request):
        body = {} if request.url.path.endswith("/cost") else {"status": "completed", "answer": " "}
        return httpx.Response(200, json=body)

    with httpx.Client(transport=httpx.MockTransport(backend), base_url="https://demo.test") as client:
        page = AppTest.from_string(
            "import streamlit as st\nfrom app.interactive_views import render_live_status\n"
            "from app.streamlit_app import show_turn\n"
            "if 'result' not in st.session_state:\n"
            "    st.session_state.result = render_live_status()\n"
            "else:\n"
            "    show_turn({'question': 'Payment?', 'live_id': 'empty', "
            "'live_result': st.session_state.result}, False, set())"
        )
        page.session_state["_visitor_http"] = client
        page.session_state["visitor"] = {"id": "visitor"}
        page.session_state["live_run"] = "empty"
        page.run()
        assert not page.exception
        assert any("returned no answer" in message.value for message in page.markdown)
        page.session_state["live_run"] = "new-run"
        page.query_params["lang"] = "pt-BR"
        page.run()
        assert not page.exception
        assert any("não retornou uma resposta" in message.value for message in page.markdown)
        assert page.session_state.result["answer"] == " "
        page.query_params["lang"] = "en"
        page.run()
        assert any("returned no answer" in message.value for message in page.markdown)


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        ({"status": "completed", "answer": "Original provider answer"}, "Original provider answer"),
        ({"status": "completed", "answer": "", "error": "Original provider error"}, "Original provider error"),
        ({"status": "cancelled", "answer": ""}, "Situação da execução: cancelada"),
    ],
)
def test_historical_live_result_preserves_provider_content_and_status(result, expected):
    page = AppTest.from_string(
        "import streamlit as st\nfrom app.streamlit_app import show_turn\n"
        "show_turn({'question': 'Payment?', 'live_id': 'old', "
        "'live_result': st.session_state.result}, False, set())"
    )
    page.session_state["result"] = result.copy()
    page.query_params["lang"] = "pt-BR"
    page.run()
    assert not page.exception
    assert any(expected in message.value for message in page.markdown)
    assert page.session_state.result == result


@pytest.mark.parametrize(
    "locale, ledger, account, title, error",
    [
        (
            "en",
            "Show ledger",
            "Ledger account",
            "Inspect this copy",
            "Could not show the ledger. Check the account ID or use the case account C-0412.",
        ),
        (
            "pt-BR",
            "Mostrar razão",
            "Conta no razão",
            "Inspecionar esta cópia",
            "Não foi possível mostrar o razão. Confira o identificador da conta ou use a conta do caso C-0412.",
        ),
    ],
)
def test_ledger_error_clears_previous_result_and_allows_retry(tmp_path, locale, ledger, account, title, error):
    with TestClient(build_wired_app(runtime_dir=tmp_path, store=FileBranchStore(tmp_path / "sandbox"))) as client:
        page = _page("render_sandbox", client)
        _button(page, "Preview change").click().run()
        _button(page, "Commit change").click().run()
        page.query_params["lang"] = locale
        page.run()
        _button(page, ledger).click().run()
        assert page.dataframe
        next(item for item in page.text_input if item.label == account).input("C-9999999")
        _button(page, ledger).click().run()
        assert [item.value for item in page.error] == [error]
        assert "branch_read" not in page.session_state
        assert page.success
        assert any(item.value == title for item in page.subheader)
        assert any("private copy" in item.value or "cópia privada" in item.value for item in page.markdown)
        next(item for item in page.text_input if item.label == account).input("C-0412")
        _button(page, ledger).click().run()
        assert not page.error and page.dataframe


@pytest.mark.parametrize(
    "locale, rate, preview, commit, negative, precision",
    [
        (
            "en",
            "Exchange rate",
            "Preview change",
            "Commit change",
            "Enter an exchange rate greater than zero.",
            "Use at most eight decimal places for the exchange rate.",
        ),
        (
            "pt-BR",
            "Taxa de câmbio",
            "Pré-visualizar alteração",
            "Confirmar alteração",
            "Informe uma taxa de câmbio maior que zero.",
            "Use até oito casas decimais na taxa de câmbio.",
        ),
    ],
)
def test_rate_errors_distinguish_sign_and_precision(tmp_path, locale, rate, preview, commit, negative, precision):
    with TestClient(build_wired_app(runtime_dir=tmp_path, store=FileBranchStore(tmp_path / "sandbox"))) as client:
        page = _page("render_sandbox", client)
        page.query_params["lang"] = locale
        page.run()
        for value, message in (("-1", negative), ("5.412500001", precision)):
            next(item for item in page.text_input if item.label == rate).input(value)
            _button(page, preview).click().run()
            assert [item.value for item in page.error] == [message]
            assert not any(button.label == commit for button in page.button)
        next(item for item in page.text_input if item.label == rate).input("5.41250000")
        _button(page, preview).click().run()
        assert not page.error and not _button(page, commit).disabled


@pytest.mark.parametrize(
    "case, kind, record",
    [
        ("S01", KIND_FX_ADJUSTMENT, "R-0731"),
        ("S02", KIND_DUPLICATE, "TX-2051"),
        ("S03", KIND_DEADLINE, "CB-0310"),
    ],
)
@pytest.mark.parametrize("locale", ["en", "pt-BR"])
def test_default_change_uses_a_case_record(tmp_path, locale, case, kind, record):
    with TestClient(build_wired_app(runtime_dir=tmp_path, store=FileBranchStore(tmp_path / "sandbox"))) as client:
        page = _page("render_sandbox", client, case=case)
        page.query_params["lang"] = locale
        page.run()
        assert page.selectbox[1].value == kind
        assert page.text_input[0].value == record


@pytest.mark.parametrize(
    "locale, preview, commit, undo, reset, reason",
    [
        ("en", "Preview change", "Commit change", "Undo last change", "Reset to published case", "Reason (optional)"),
        (
            "pt-BR",
            "Pré-visualizar alteração",
            "Confirmar alteração",
            "Desfazer última alteração",
            "Restaurar caso publicado",
            "Motivo (opcional)",
        ),
    ],
)
def test_reset_restores_defaults_but_undo_keeps_manual_choice(tmp_path, locale, preview, commit, undo, reset, reason):
    with TestClient(build_wired_app(runtime_dir=tmp_path, store=FileBranchStore(tmp_path / "sandbox"))) as client:
        page = _page("render_sandbox", client, case="S03")
        page.query_params["lang"] = locale
        page.run()
        page.selectbox[1].select(KIND_NOTE).run()
        page.text_area[0].input("Example note")
        next(field for field in page.text_input if field.label == reason).input("Example reason")
        _button(page, preview).click().run()
        _button(page, commit).click().run()
        _button(page, undo).click().run()
        assert page.selectbox[1].value == KIND_NOTE
        assert page.text_area[0].value == "Example note"
        _button(page, preview).click().run()
        _button(page, commit).click().run()
        _button(page, reset).click().run()
        assert _button(page, reset).disabled
        assert page.selectbox[1].value == KIND_DEADLINE
        assert page.text_input[0].value == "CB-0310"
        assert next(field for field in page.text_input if field.label == reason).value == ""
        page.selectbox[1].select(KIND_NOTE).run()
        assert page.text_area[0].value == ""


@pytest.mark.parametrize(
    "locale, retry_after, expected",
    [
        ("en", "1", "Too many requests. Wait 1 second and try again."),
        ("en", "3", "Too many requests. Wait 3 seconds and try again."),
        ("pt-BR", "1", "Muitas solicitações. Aguarde 1 segundo e tente novamente."),
        ("pt-BR", "3", "Muitas solicitações. Aguarde 3 segundos e tente novamente."),
        ("en", None, "the session holds 1 live branches and the cap is 1"),
        ("pt-BR", None, "O limite de recursos foi atingido. Encerre a sessão para iniciar outra."),
    ],
)
def test_preview_distinguishes_request_limit_from_copy_limit(locale, retry_after, expected):
    import httpx

    def backend(request):
        if request.url.path == "/v1/sessions":
            return httpx.Response(201, json={"id": "visitor"})
        assert request.url.path == "/v1/sandboxes"
        detail = (
            "the session made more than 120 requests in 60 seconds"
            if retry_after
            else "the session holds 1 live branches and the cap is 1"
        )
        return httpx.Response(
            429,
            json={"code": "RESOURCE_LIMIT_EXCEEDED", "message": detail},
            headers={"Retry-After": retry_after} if retry_after else {},
        )

    with httpx.Client(transport=httpx.MockTransport(backend), base_url="https://demo.test") as client:
        page = _page("render_sandbox", client)
        page.query_params["lang"] = locale
        page.run()
        _button(page, "Preview change" if locale == "en" else "Pré-visualizar alteração").click().run()
        assert [item.value for item in page.error] == [expected]
        assert any("RESOURCE_LIMIT_EXCEEDED" in item.value for item in page.caption)


@pytest.mark.parametrize(
    "case, transaction, en, pt",
    [
        ("S06", "TX-2090", "This refund has no payout yet.", "Este reembolso ainda não foi pago."),
        ("S09", "TX-2095", "This refund has no payout yet.", "Este reembolso ainda não foi pago."),
        (
            "S07",
            "TX-2030",
            "The payment and refund use the same currency.",
            "O pagamento e o reembolso usam a mesma moeda.",
        ),
    ],
)
@pytest.mark.parametrize("locale", ["en", "pt-BR"])
def test_refund_without_conversion_offers_a_usable_preview(tmp_path, locale, case, transaction, en, pt):
    with TestClient(build_wired_app(runtime_dir=tmp_path, store=FileBranchStore(tmp_path / "sandbox"))) as client:
        page = _page("render_sandbox", client, case=case)
        page.query_params["lang"] = locale
        page.run()
        assert page.selectbox[1].value == KIND_DUPLICATE
        assert page.text_input[0].value == transaction
        assert not any("exchange rate" in name or "taxa de câmbio" in name for name in page.selectbox[1].options)
        assert any((en if locale == "en" else pt) in item.value for item in page.info)
        _button(page, "Preview change" if locale == "en" else "Pré-visualizar alteração").click().run()
        assert not page.error and not page.exception
        assert not _button(page, "Commit change" if locale == "en" else "Confirmar alteração").disabled


@pytest.mark.parametrize(
    "locale, preview, expected",
    [
        ("en", "Preview change", "Check that the refund was paid before adjusting its exchange rate."),
        ("pt-BR", "Pré-visualizar alteração", "Confira se o reembolso foi pago antes de ajustar a taxa de câmbio."),
    ],
)
def test_fx_preview_explains_invalid_refund_state(locale, preview, expected):
    import httpx

    def backend(request):
        if request.url.path == "/v1/sessions":
            return httpx.Response(201, json={"id": "visitor"})
        if request.url.path == "/v1/sandboxes":
            return httpx.Response(201, json={"id": "copy", "revision": 0})
        assert request.url.path == "/v1/sandboxes/copy/mutations/preview"
        return httpx.Response(422, json={"code": "INVALID_STATE", "message": "the refund was not paid"})

    with httpx.Client(transport=httpx.MockTransport(backend), base_url="https://demo.test") as client:
        page = _page("render_sandbox", client)
        page.query_params["lang"] = locale
        page.run()
        _button(page, preview).click().run()
        assert [item.value for item in page.error] == [expected]
        assert any("INVALID_STATE" in item.value for item in page.caption)


def test_s03_language_switch_keeps_change_without_conflicting_default(tmp_path, caplog):
    with TestClient(build_wired_app(runtime_dir=tmp_path, store=FileBranchStore(tmp_path / "sandbox"))) as client:
        page = _page("render_sandbox", client, case="S03")
        assert page.selectbox[1].value == KIND_DEADLINE
        page.selectbox[1].select(KIND_NOTE).run()
        page.query_params["lang"] = "pt-BR"
        page.run()
        assert not page.exception
        change = page.selectbox[1]
        assert change.label == "Alteração"
        assert change.value == KIND_NOTE
        assert change.proto.default == 0
        assert "set via the Session State API" not in caplog.text
