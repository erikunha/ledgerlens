"""Check that the explorer keeps identifiers and filters across languages."""

import json
from datetime import date
from pathlib import Path

import pyarrow as pa
import pytest
from streamlit.testing.v1 import AppTest

from app import data_explorer


def test_presentation_preserves_unknown_values_and_raw_fields(monkeypatch):
    monkeypatch.setattr(data_explorer, "is_pt", lambda: True)
    monkeypatch.setattr(data_explorer, "tr", lambda en, pt: pt)
    source = {"id": "TX-1234", "status": "captured", "amount_minor": 100}
    assert data_explorer._column_label(data_explorer.TRANSACTIONS, "id") == "ID do pagamento"
    assert data_explorer._display_value("status", source["status"]) == "Capturado"
    assert data_explorer._display_value("status", "future") == "future"
    assert data_explorer._display_value("id", source["id"]) == "TX-1234"
    assert source == {"id": "TX-1234", "status": "captured", "amount_minor": 100}


def test_portuguese_filters_keep_original_keys_and_values(monkeypatch):
    rows = [
        dict.fromkeys(data_explorer.COLUMNS[data_explorer.TRANSACTIONS])
        | {"id": "TX-1234", "created_at": "2026-09-01", "status": "captured", "currency": "BRL"},
        dict.fromkeys(data_explorer.COLUMNS[data_explorer.TRANSACTIONS])
        | {"id": "TX-5678", "created_at": "2026-09-02", "status": "failed", "currency": "USD"},
    ]
    monkeypatch.setattr(data_explorer, "explore_rows", lambda *args, **kwargs: rows)
    page = AppTest.from_string(f"""
from pathlib import Path
from app.data_explorer import render_explorer
render_explorer(Path({str(Path("sample"))!r}), "sample", None, None)
""")
    page.query_params["lang"] = "pt-BR"
    page.run()
    assert not page.exception
    assert [tab.label for tab in page.tabs] == ["Registros", "Eventos"]
    assert page.selectbox[0].options[0] == "Todos os dados da conta"
    widget = next(item for item in page.multiselect if item.label == "Status")
    assert set(widget.options) == {"Capturado", "Falhou"}
    assert widget.proto.placeholder == "Todos os status"
    assert page.date_input[0].proto.format == "DD/MM/YYYY"
    widget.set_value(["captured"]).run()
    assert not page.exception
    assert page.dataframe[0].value["ID do pagamento"].tolist() == ["TX-1234"]
    assert page.dataframe[0].value["Status"].tolist() == ["Capturado"]
    assert rows[0]["status"] == "captured"

    page.query_params["lang"] = "en"
    page.run()
    assert not page.exception
    assert [tab.label for tab in page.tabs] == ["Records", "Events"]
    assert page.dataframe[0].value["Payment ID"].tolist() == ["TX-1234"]


@pytest.mark.parametrize("full_sample", [False, True])
def test_dataset_labels_and_selection_across_languages(monkeypatch, full_sample):
    datasets = [
        ("transactions", "Transactions", "Transações"),
        ("refunds", "Refunds", "Reembolsos"),
        ("chargebacks", "Disputes", "Contestações"),
        ("fx_applied", "FX applications", "Aplicações de câmbio"),
        ("settlements", "Settlements", "Liquidações"),
    ]
    if full_sample:
        datasets.extend(
            [
                ("customers", "Customers", "Clientes"),
                ("merchants", "Merchants", "Estabelecimentos"),
                ("projector_state", "Projector state", "Estado do projetor"),
            ]
        )
    monkeypatch.setattr(data_explorer, "explore_rows", lambda *args, **kwargs: [])
    monkeypatch.setattr(data_explorer, "explore_schema", lambda path, table: f"CREATE TABLE {table} ();")
    page = AppTest.from_string(f"""
from pathlib import Path
from app.data_explorer import render_explorer
render_explorer(Path("sample"), "sample", None, None, full_sample={full_sample})
""")
    page.query_params["lang"] = "pt-BR"
    page.run()
    for table, _, _ in datasets:
        page.selectbox[1].select(table).run()
        for locale, labels in (
            ("en", [english for _, english, _ in datasets]),
            ("pt-BR", [portuguese for _, _, portuguese in datasets]),
        ):
            page.query_params["lang"] = locale
            page.run()
            assert not page.exception
            assert page.selectbox[1].options == labels
            assert page.selectbox[1].value == table
            if full_sample:
                assert page.code[0].value == f"CREATE TABLE {table} ();"


def test_database_mode_keeps_raw_values_and_reset_filters(monkeypatch):
    row = {field: None for field in data_explorer.COLUMNS[data_explorer.TRANSACTIONS]}
    row.update(id="TX-1234", created_at="2026-09-01", status="captured", currency="BRL")
    monkeypatch.setattr(data_explorer, "explore_rows", lambda *args, **kwargs: [row])
    monkeypatch.setattr(data_explorer, "explore_schema", lambda *args: "CREATE TABLE transactions ();")
    page = AppTest.from_string("""
from pathlib import Path
from app.data_explorer import render_explorer
render_explorer(Path("sample"), "sample", None, None, full_sample=True)
""")
    page.query_params["lang"] = "pt-BR"
    page.run()
    assert not page.exception
    frame = page.dataframe[0].value
    assert frame["status"].tolist() == ["captured"]
    assert page.expander[0].proto.expanded
    page.text_input[0].set_value("missing").run()
    assert not page.dataframe
    next(button for button in page.button if button.label == "Limpar filtros").click().run()
    assert not page.exception
    assert page.text_input[0].value == ""
    assert page.dataframe[0].value["id"].tolist() == ["TX-1234"]


def test_explorer_filters_are_separate_from_results_and_reset_in_each_locale(monkeypatch):
    row = dict.fromkeys(data_explorer.COLUMNS[data_explorer.TRANSACTIONS])
    row.update(id="TX-1234", created_at="2026-09-01", status="captured", currency="BRL")
    monkeypatch.setattr(data_explorer, "explore_rows", lambda *args, **kwargs: [row])
    page = AppTest.from_string("""
from pathlib import Path
from app.data_explorer import render_explorer
render_explorer(Path("sample"), "sample", None, None)
""")
    for locale, reset in (("en", "Clear filters"), ("pt-BR", "Limpar filtros")):
        page.query_params["lang"] = locale
        page.run()
        assert not page.exception
        assert page.columns[0].text_input and not page.columns[0].dataframe
        assert page.columns[1].dataframe
        page.text_input[0].set_value("missing").run()
        assert page.info
        next(button for button in page.button if button.label == reset).click().run()
        assert len(page.dataframe[0].value) == 1


def test_sample_translates_cell_values_without_changing_export_data():
    page = AppTest.from_string("""
from app.data_explorer import _show_rows, TRANSACTIONS
_show_rows([
    {"id": "TX-1", "method": "card", "status": "captured"},
    {"id": "TX-2", "method": "bank_transfer", "status": "future"},
], TRANSACTIONS, "sample", True)
""")
    page.query_params["lang"] = "pt-BR"
    page.run()
    assert not page.exception
    table = page.dataframe[0]
    assert table.value["method"].tolist() == ["card", "bank_transfer"]
    assert table.value["status"].tolist() == ["captured", "future"]
    display = pa.ipc.open_stream(table.proto.arrow_data.styler.display_values).read_all().to_pydict()
    assert display["method"] == ["Cartão", "Transferência bancária"]
    assert display["status"] == ["Capturado", "future"]
    assert display["id"] == ["TX-1", "TX-2"]


def test_sample_columns_allow_space_for_portuguese_labels_and_methods():
    page = AppTest.from_string("""
from app.data_explorer import _show_rows, CHARGEBACKS, TRANSACTIONS
_show_rows([{"transaction_id": "TX-1", "reason_code": "10.4"}], CHARGEBACKS, "disputes", True)
_show_rows([{"method": "bank_transfer", "status": "refunded"}], TRANSACTIONS, "sample", True)
""")
    page.query_params["lang"] = "pt-BR"
    page.run()
    assert not page.exception
    disputes, payments = [json.loads(table.proto.columns) for table in page.dataframe]
    assert disputes["transaction_id"]["label"] == "ID do pagamento"
    assert disputes["reason_code"]["label"] == "Código do motivo"
    assert disputes["transaction_id"]["width"] >= 160
    assert disputes["reason_code"]["width"] >= 160
    assert payments["method"]["width"] >= 200
    assert payments["status"]["width"] >= 160


def test_null_payment_fields_use_a_localized_placeholder():
    page = AppTest.from_string("""
from app.data_explorer import _show_rows, TRANSACTIONS
_show_rows([{"id": "TX-1", "card_brand": None}], TRANSACTIONS, "sample", True)
""")
    for locale, expected in (("en", "No value"), ("pt-BR", "Sem valor")):
        page.query_params["lang"] = locale
        page.run()
        assert page.dataframe[0].proto.placeholder == expected
        assert page.dataframe[0].value["card_brand"].isna().all()


def test_events_recover_from_empty_search_in_both_languages():
    for locale, reset in (("en", "Clear filters"), ("pt-BR", "Limpar filtros")):
        page = AppTest.from_file(str(Path("app/streamlit_app.py").resolve()), default_timeout=60)
        page.query_params.update(lang=locale, view="explore-data")
        page.run()
        page.session_state["explorer-tabs-sample"] = page.tabs[1].label
        page.run()
        assert "event_id" in page.dataframe[0].value.columns
        page.text_input[0].set_value("NO-MATCH").run()
        assert not page.dataframe
        next(button for button in page.button if button.label == reset).click().run()
        assert not page.exception
        assert "event_id" in page.dataframe[0].value.columns


def test_schema_explains_sql_and_preserves_raw_definition(monkeypatch):
    schema = "CREATE TABLE transactions (id text PRIMARY KEY);"
    monkeypatch.setattr(data_explorer, "explore_schema", lambda *args: schema)
    page = AppTest.from_string("""
from pathlib import Path
from app.data_explorer import _show_schema, TRANSACTIONS
_show_schema(Path("sample"), TRANSACTIONS)
""")
    for locale, description in (
        ("en", "SQL definition for transactions, including column types and constraints."),
        ("pt-BR", "Definição SQL de transactions, incluindo tipos de colunas e restrições."),
    ):
        page.query_params["lang"] = locale
        page.run()
        assert not page.exception
        assert page.expander[0].proto.expanded
        assert page.expander[0].caption[0].value == description
        assert page.expander[0].code[0].value == schema


def test_event_details_label_metadata_and_preserve_payload():
    page = AppTest.from_string("""
from app.data_explorer import _inspect_event
_inspect_event([{
    "event_id": 27, "type": "payment.captured", "aggregate_id": "TX-27",
    "aggregate_type": "transaction", "occurred_at": "2026-09-01T10:00:00Z",
    "payload": {"currency": "BRL", "status": "captured", "amount_minor": 100}
}], "sample", "tabs")
""")
    for locale, labels in (
        ("en", ("Event ID", "Event type", "Occurred at", "Aggregate ID", "Aggregate type")),
        ("pt-BR", ("ID do evento", "Tipo de evento", "Ocorrido em", "ID do agregado", "Tipo de agregado")),
    ):
        page.query_params["lang"] = locale
        page.run()
        page.selectbox[0].set_value(27).run()
        assert not page.exception
        assert tuple(item.value for item in page.caption) == labels
        assert [item.value for item in page.text] == [
            "27",
            "Pagamento capturado" if locale == "pt-BR" else "payment.captured",
            "2026-09-01T10:00:00Z",
            "TX-27",
            "Pagamento" if locale == "pt-BR" else "transaction",
        ]
        assert '"status": "captured"' in page.get("json")[0].value


def test_reset_sends_empty_values_to_existing_browser_widgets(monkeypatch):
    state = {"tx-search": "TX", "tx-start": "2026-12-21", "tx-currency": ["BRL"], "tx-page": 2}
    monkeypatch.setattr(data_explorer.st, "session_state", state)
    data_explorer._clear_filters("tx")
    assert state == {"tx-search": "", "tx-start": None, "tx-currency": [], "tx-page": 1}


@pytest.mark.parametrize("dataset", [data_explorer.TRANSACTIONS, data_explorer.EVENTS])
def test_date_filters_preserve_range_across_languages_and_clear(monkeypatch, dataset):
    rows_by_dataset = {
        kind: [
            dict.fromkeys(data_explorer.COLUMNS[kind])
            | {
                identifier: value,
                data_explorer.DATE_FIELDS[kind]: f"2026-09-0{day}",
            }
            for day, value in enumerate(values, start=1)
        ]
        for kind, identifier, values in (
            (data_explorer.TRANSACTIONS, "id", ["TX-1", "TX-2", "TX-3"]),
            (data_explorer.EVENTS, "event_id", [1, 2, 3]),
        )
    }
    monkeypatch.setattr(data_explorer, "explore_rows", lambda path, kind, *args, **kwargs: rows_by_dataset[kind])
    monkeypatch.setattr(data_explorer, "explore_schema", lambda *args: "CREATE TABLE sample ();")
    page = AppTest.from_string("""
from pathlib import Path
from app.data_explorer import render_explorer
render_explorer(Path("sample"), "sample", None, None, full_sample=True)
""")
    page.query_params["lang"] = "pt-BR"
    page.run()
    if dataset == data_explorer.EVENTS:
        page.session_state["explorer-tabs-sample"] = page.tabs[1].label
        page.run()
    assert not page.exception
    day = date(2026, 9, 2)
    page.date_input[0].set_value(day).run()
    page.date_input[1].set_value(day).run()
    identifier = "event_id" if dataset == data_explorer.EVENTS else "id"
    expected = [rows_by_dataset[dataset][1][identifier]]
    assert page.dataframe[0].value[identifier].tolist() == expected

    for locale, date_format in (("en", "YYYY-MM-DD"), ("pt-BR", "DD/MM/YYYY")):
        page.query_params["lang"] = locale
        page.run()
        assert not page.exception
        assert all(widget.proto.format == date_format for widget in page.date_input)
        assert [widget.value for widget in page.date_input] == [day, day]
        assert page.dataframe[0].value[identifier].tolist() == expected

    page.text_input[0].set_value("missing").run()
    assert not page.dataframe
    next(button for button in page.button if button.label == "Limpar filtros").click().run()
    assert not page.exception
    assert [widget.value for widget in page.date_input] == [None, None]
    assert page.dataframe[0].value[identifier].tolist() == [row[identifier] for row in rows_by_dataset[dataset]]


def test_payment_language_switch_keeps_scope_without_conflicting_default(monkeypatch, caplog):
    rows = [
        dict.fromkeys(data_explorer.COLUMNS[data_explorer.TRANSACTIONS]) | {"id": payment}
        for payment in ("TX-2", "TX-1")
    ]
    monkeypatch.setattr(data_explorer, "explore_rows", lambda *args, **kwargs: rows)
    page = AppTest.from_string("""
from pathlib import Path
from app.data_explorer import render_explorer
render_explorer(Path("sample"), "sample", "TX-2", None)
""")
    page.query_params["lang"] = "en"
    page.run()
    assert page.selectbox[0].value == "TX-2"
    page.selectbox[0].select("TX-1").run()
    page.query_params["lang"] = "pt-BR"
    page.run()
    assert not page.exception
    scope = page.selectbox[0]
    assert scope.options == ["Todos os dados da conta", "TX-1", "TX-2"]
    assert scope.value == "TX-1"
    assert scope.proto.default == 0
    assert "set via the Session State API" not in caplog.text
