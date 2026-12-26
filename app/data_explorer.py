"""Browse the sample ledger or inspect account records before drafting a question."""

from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

import pandas as pd
import streamlit as st

from app.language import is_pt, localized_key, tr
from ledgerlens.api.explorer import (
    CHARGEBACKS,
    CUSTOMERS,
    EVENTS,
    FX,
    MERCHANTS,
    PROJECTOR_STATE,
    REFUNDS,
    SETTLEMENTS,
    TRANSACTIONS,
    explore_rows,
    explore_schema,
)

RECORDS_TAB = "Records"
EVENTS_TAB = "Events"
RECORDS_TAB_PT = "Registros"
EVENTS_TAB_PT = "Eventos"
ALL_ACCOUNT_DATA = "All account data"
ALL_SAMPLE_DATA = "All sample data"
ROWS_PER_PAGE = 100

ID = "id"
TRANSACTION_ID = "transaction_id"
EVENT_ID = "event_id"
EVENT_UID = "event_uid"
EVENT_TYPE = "type"
AGGREGATE_ID = "aggregate_id"
AGGREGATE_TYPE = "aggregate_type"
PAYLOAD = "payload"
STATUS = "status"
STAGE = "stage"
CURRENCY = "currency"
REQUESTED_CURRENCY = "requested_currency"
PAYOUT_CURRENCY = "payout_currency"
FROM_CURRENCY = "from_currency"
TO_CURRENCY = "to_currency"
CREATED_AT = "created_at"
OPENED_AT = "opened_at"
APPLIED_AT = "applied_at"
PERIOD_START = "period_start"
OCCURRED_AT = "occurred_at"
ONBOARDED_AT = "onboarded_at"
BILLING_CURRENCY = "billing_currency"
SETTLEMENT_CURRENCY = "settlement_currency"
DISPLAY_NAME = "display_name"
NAME = "name"
ID_SUFFIX = "_id"

ACCOUNT_RECORDS = (TRANSACTIONS, REFUNDS, CHARGEBACKS, FX, SETTLEMENTS)
DATASET_LABELS = {
    TRANSACTIONS: "Transactions",
    REFUNDS: "Refunds",
    CHARGEBACKS: "Disputes",
    FX: "FX applications",
    SETTLEMENTS: "Settlements",
    CUSTOMERS: "Customers",
    MERCHANTS: "Merchants",
    PROJECTOR_STATE: "Projector state",
}
SAMPLE_RECORDS = tuple(DATASET_LABELS)
NAME_FIELDS = {CUSTOMERS: DISPLAY_NAME, MERCHANTS: NAME, PROJECTOR_STATE: NAME}
RECORD_NAMES = {TRANSACTIONS: "payment", REFUNDS: "refund", CHARGEBACKS: "dispute", SETTLEMENTS: "settlement"}
AGGREGATE_DATASETS = {
    "transaction": TRANSACTIONS,
    "refund": REFUNDS,
    "chargeback": CHARGEBACKS,
    "settlement": SETTLEMENTS,
}
ID_LABELS = {
    TRANSACTIONS: "Payment ID",
    REFUNDS: "Refund ID",
    CHARGEBACKS: "Dispute ID",
    FX: "FX ID",
    SETTLEMENTS: "Settlement ID",
}
DATE_FIELDS = {
    TRANSACTIONS: CREATED_AT,
    REFUNDS: CREATED_AT,
    CHARGEBACKS: OPENED_AT,
    FX: APPLIED_AT,
    SETTLEMENTS: PERIOD_START,
    EVENTS: OCCURRED_AT,
    CUSTOMERS: CREATED_AT,
    MERCHANTS: ONBOARDED_AT,
}
CURRENCY_FIELDS = {
    TRANSACTIONS: (CURRENCY,),
    REFUNDS: (REQUESTED_CURRENCY, PAYOUT_CURRENCY),
    CHARGEBACKS: (CURRENCY,),
    FX: (FROM_CURRENCY, TO_CURRENCY),
    SETTLEMENTS: (CURRENCY,),
    CUSTOMERS: (BILLING_CURRENCY,),
    MERCHANTS: (SETTLEMENT_CURRENCY,),
}
COLUMNS = {
    TRANSACTIONS: (
        ID,
        CREATED_AT,
        STATUS,
        "amount_minor",
        CURRENCY,
        "method",
        "merchant_id",
        "customer_id",
        "card_brand",
        "captured_at",
    ),
    REFUNDS: (
        ID,
        TRANSACTION_ID,
        CREATED_AT,
        STATUS,
        "requested_amount_minor",
        REQUESTED_CURRENCY,
        "payout_amount_minor",
        PAYOUT_CURRENCY,
        "reason",
        "resolved_at",
        "fx_applied_id",
    ),
    CHARGEBACKS: (
        ID,
        TRANSACTION_ID,
        OPENED_AT,
        STAGE,
        "amount_minor",
        CURRENCY,
        "reason_code",
        "deadline",
        "resolved_at",
    ),
    FX: (ID, TRANSACTION_ID, APPLIED_AT, "kind", FROM_CURRENCY, TO_CURRENCY, "applied_rate", "refund_id"),
    SETTLEMENTS: (
        ID,
        PERIOD_START,
        "period_end",
        STATUS,
        "gross_minor",
        "refunds_minor",
        "fees_minor",
        "net_minor",
        "carried_minor",
        CURRENCY,
        "expected_payout_date",
        "paid_at",
        "merchant_id",
    ),
    EVENTS: (EVENT_ID, OCCURRED_AT, EVENT_TYPE, AGGREGATE_ID, AGGREGATE_TYPE),
}
COLUMN_LABELS = {
    TRANSACTION_ID: "Payment ID",
    EVENT_TYPE: "Event type",
    "fx_applied_id": "FX ID",
}
MIN_COLUMN_WIDTH = 120
NAME_COLUMN_WIDTH = 260
DATE_COLUMN_WIDTH = 230
DATE_COLUMNS = {
    *DATE_FIELDS.values(),
    "captured_at",
    "resolved_at",
    "deadline",
    "period_end",
    "expected_payout_date",
    "paid_at",
    "ingested_at",
}
HEADER_CHAR_WIDTH = 9
HEADER_PADDING = 48
EVENT_UID_LENGTH = 64

DATASET_LABELS_PT = {
    TRANSACTIONS: "Transações",
    REFUNDS: "Reembolsos",
    CHARGEBACKS: "Contestações",
    FX: "Aplicações de câmbio",
    SETTLEMENTS: "Liquidações",
    CUSTOMERS: "Clientes",
    MERCHANTS: "Estabelecimentos",
    PROJECTOR_STATE: "Estado do projetor",
}
RECORD_NAMES_PT = {
    TRANSACTIONS: "pagamento",
    REFUNDS: "reembolso",
    CHARGEBACKS: "contestação",
    SETTLEMENTS: "liquidação",
}
FIELD_LABELS_PT = {
    ID: "ID",
    TRANSACTION_ID: "ID do pagamento",
    STATUS: "Status",
    STAGE: "Etapa",
    EVENT_ID: "ID do evento",
    EVENT_UID: "UID do evento",
    EVENT_TYPE: "Tipo de evento",
    AGGREGATE_ID: "ID do agregado",
    AGGREGATE_TYPE: "Tipo de agregado",
    PAYLOAD: "Dados do evento",
    CURRENCY: "Moeda",
    REQUESTED_CURRENCY: "Moeda solicitada",
    PAYOUT_CURRENCY: "Moeda do repasse",
    FROM_CURRENCY: "Moeda de origem",
    TO_CURRENCY: "Moeda de destino",
    CREATED_AT: "Criado em",
    OPENED_AT: "Aberto em",
    APPLIED_AT: "Aplicado em",
    OCCURRED_AT: "Ocorrido em",
    PERIOD_START: "Início do período",
    ONBOARDED_AT: "Cadastrado em",
    BILLING_CURRENCY: "Moeda de cobrança",
    SETTLEMENT_CURRENCY: "Moeda de liquidação",
    DISPLAY_NAME: "Nome de exibição",
    NAME: "Nome",
    "amount_minor": "Valor em unidades menores",
    "method": "Método",
    "merchant_id": "ID do estabelecimento",
    "customer_id": "ID do cliente",
    "card_brand": "Bandeira do cartão",
    "captured_at": "Capturado em",
    "requested_amount_minor": "Valor solicitado em unidades menores",
    "payout_amount_minor": "Valor do repasse em unidades menores",
    "reason": "Motivo",
    "resolved_at": "Resolvido em",
    "fx_applied_id": "ID do câmbio",
    "reason_code": "Código do motivo",
    "deadline": "Prazo",
    "kind": "Tipo",
    "applied_rate": "Taxa aplicada",
    "refund_id": "ID do reembolso",
    "period_end": "Fim do período",
    "gross_minor": "Bruto em unidades menores",
    "refunds_minor": "Reembolsos em unidades menores",
    "fees_minor": "Taxas em unidades menores",
    "net_minor": "Líquido em unidades menores",
    "carried_minor": "Saldo transferido em unidades menores",
    "expected_payout_date": "Data prevista do repasse",
    "paid_at": "Pago em",
    "country": "País",
    "category": "Categoria",
    "fx_plan": "Plano de câmbio",
    "refund_window_days": "Prazo de reembolso em dias",
    "last_event_id": "ID do último evento",
    "card_fingerprint": "Impressão digital do cartão",
    "origin": "Origem",
    "source_ref": "Referência da fonte",
    "ingested_at": "Ingerido em",
}
ID_LABELS_PT = {
    TRANSACTIONS: "ID do pagamento",
    REFUNDS: "ID do reembolso",
    CHARGEBACKS: "ID da contestação",
    FX: "ID do câmbio",
    SETTLEMENTS: "ID da liquidação",
    CUSTOMERS: "ID do cliente",
    MERCHANTS: "ID do estabelecimento",
}
STATUS_LABELS_PT = {
    "authorized": "Autorizado",
    "captured": "Capturado",
    "failed": "Falhou",
    "refunded": "Reembolsado",
    "partially_refunded": "Parcialmente reembolsado",
    "disputed": "Em contestação",
    "charged_back": "Estornado",
    "requested": "Solicitado",
    "paid": "Pago",
    "rejected": "Rejeitado",
    "scheduled": "Agendado",
    "opened": "Aberta",
    "evidence_requested": "Evidências solicitadas",
    "evidence_submitted": "Evidências enviadas",
    "won": "Ganha",
    "lost": "Perdida",
}
VALUE_LABELS_PT = {
    STATUS: STATUS_LABELS_PT,
    STAGE: STATUS_LABELS_PT,
    EVENT_TYPE: {
        "merchant.onboarded": "Estabelecimento cadastrado",
        "customer.created": "Cliente criado",
        "payment.authorized": "Pagamento autorizado",
        "payment.captured": "Pagamento capturado",
        "payment.failed": "Pagamento falhou",
        "payment.refunded": "Pagamento reembolsado",
        "payment.partially_refunded": "Pagamento parcialmente reembolsado",
        "refund.requested": "Reembolso solicitado",
        "refund.rejected": "Reembolso rejeitado",
        "fx.applied": "Câmbio aplicado",
        "chargeback.opened": "Contestação aberta",
        "chargeback.evidence_requested": "Evidências solicitadas",
        "chargeback.evidence_submitted": "Evidências enviadas",
        "chargeback.won": "Contestação ganha",
        "chargeback.lost": "Contestação perdida",
        "settlement.settled": "Liquidação concluída",
        "payout.paid": "Repasse pago",
    },
    AGGREGATE_TYPE: {
        "merchant": "Estabelecimento",
        "customer": "Cliente",
        "transaction": "Pagamento",
        "refund": "Reembolso",
        "chargeback": "Contestação",
        "settlement": "Liquidação",
    },
    "method": {
        "card": "Cartão",
        "wallet": "Carteira digital",
        "bank_transfer": "Transferência bancária",
        "voucher": "Vale",
        "boleto": "Boleto",
        "pix": "Pix",
    },
    "kind": {"charge": "Cobrança", "refund": "Reembolso"},
    "category": {
        "travel": "Viagens",
        "saas": "SaaS",
        "retail": "Varejo",
        "food": "Alimentação",
        "gaming": "Jogos",
        "marketplace": "Marketplace",
    },
    "fx_plan": {"standard": "Padrão", "markup": "Com margem"},
}


def _display_value(field: str, value: Any) -> Any:
    if is_pt() and isinstance(value, str):
        return VALUE_LABELS_PT.get(field, {}).get(value, value)
    return value


Row = dict[str, Any]
PrepareDraft = Callable[[str, list[str]], None]


def _options(rows: list[Row], fields: tuple[str, ...]) -> list[str]:
    return sorted({row[field] for row in rows for field in fields if row.get(field)})


def _matches_id(row: Row, search: str) -> bool:
    return any(
        search in str(value).casefold()
        for field, value in row.items()
        if value is not None and (field in (ID, EVENT_UID) or field.endswith(ID_SUFFIX))
    )


def _reset_page(key: str) -> None:
    if f"{key}-page" in st.session_state:
        st.session_state[f"{key}-page"] = 1


def _clear_filters(key: str) -> None:
    # Streamlit keeps browser values for mounted widgets unless the server sends a replacement.
    for suffix, value in (
        ("search", ""),
        ("start", None),
        ("end", None),
        ("status", []),
        ("currency", []),
        ("type", []),
    ):
        field = f"{key}-{suffix}"
        if field in st.session_state:
            st.session_state[field] = value
    _reset_page(key)
    st.session_state.pop(f"{key}-inspect", None)


def _filtered(rows: list[Row], dataset: str, key: str) -> list[Row]:
    date_field = DATE_FIELDS.get(dataset)
    name_field = NAME_FIELDS.get(dataset)
    reset = {"on_change": _reset_page, "args": (key,)}
    if date_field:
        identity = st.container()
        after = before = st
        date_format = tr("YYYY-MM-DD", "DD/MM/YYYY")
        start = after.date_input(
            tr("From date", "Data inicial"), value=None, key=localized_key(f"{key}-start"), format=date_format, **reset
        )
        end = before.date_input(
            tr("Through date", "Data final"), value=None, key=localized_key(f"{key}-end"), format=date_format, **reset
        )
    else:
        identity = st
        start = end = None
    if dataset == PROJECTOR_STATE:
        search_label = tr("Search by name", "Buscar por nome")
    else:
        search_label = (
            tr("Search by ID or name", "Buscar por ID ou nome") if name_field else tr("Search by ID", "Buscar por ID")
        )
    search = identity.text_input(search_label, key=f"{key}-search", **reset).strip().casefold()
    statuses, currencies, types = [], [], []
    status_field = STAGE if dataset == CHARGEBACKS else STATUS
    currency_fields = CURRENCY_FIELDS.get(dataset, ())
    if dataset == EVENTS:
        types = st.multiselect(
            tr("Event type", "Tipo de evento"),
            _options(rows, (EVENT_TYPE,)),
            format_func={
                value: _display_value(EVENT_TYPE, value) for value in _options(rows, (EVENT_TYPE,))
            }.__getitem__,
            key=localized_key(f"{key}-type"),
            placeholder=tr("All event types", "Todos os tipos de evento"),
            **reset,
        )
    else:
        if status_field in COLUMNS.get(dataset, ()):
            status_column = currency_column = st
            statuses = status_column.multiselect(
                tr("Status", "Status"),
                _options(rows, (status_field,)),
                format_func={
                    value: _display_value(status_field, value) for value in _options(rows, (status_field,))
                }.__getitem__,
                key=localized_key(f"{key}-status"),
                placeholder=tr("All statuses", "Todos os status"),
                **reset,
            )
        else:
            currency_column = st
        if currency_fields:
            currencies = currency_column.multiselect(
                tr("Currency", "Moeda"),
                _options(rows, currency_fields),
                key=f"{key}-currency",
                placeholder=tr("All currencies", "Todas as moedas"),
                **reset,
            )

    def matches(row: Row) -> bool:
        day = date.fromisoformat(row[date_field][:10]) if start or end else None
        return (
            (not search or _matches_id(row, search) or (name_field and search in row[name_field].casefold()))
            and (not start or day >= start)
            and (not end or day <= end)
            and (not types or row[EVENT_TYPE] in types)
            and (not statuses or row[status_field] in statuses)
            and (not currencies or any(row.get(field) in currencies for field in currency_fields))
        )

    return [row for row in rows if matches(row)]


def _column_label(dataset: str, field: str) -> str:
    if is_pt():
        return ID_LABELS_PT.get(dataset, field) if field == ID else FIELD_LABELS_PT.get(field, field)
    if field == ID:
        return ID_LABELS.get(dataset, "ID")
    if field.endswith(ID_SUFFIX):
        return COLUMN_LABELS.get(field, f"{field[: -len(ID_SUFFIX)].replace('_', ' ').capitalize()} ID")
    return COLUMN_LABELS.get(field, field.replace("_", " ").capitalize())


def _count_label(value: int) -> str:
    label = f"{value:,}"
    return label.replace(",", ".") if is_pt() else label


def _show_rows(rows: list[Row], dataset: str, key: str, full_sample: bool) -> list[Row]:
    count = len(rows)
    page_count = (count + ROWS_PER_PAGE - 1) // ROWS_PER_PAGE
    if not rows:
        st.caption(tr("0 matching rows", "0 registros encontrados"))
        return []
    if page_count > 1:
        summary, pagination = st.columns([3, 1], vertical_alignment="bottom")
        page = pagination.number_input(tr("Page", "Página"), min_value=1, max_value=page_count, key=f"{key}-page")
    else:
        summary = st
        page = 1
    first = (page - 1) * ROWS_PER_PAGE
    visible = rows[first : first + ROWS_PER_PAGE]
    total, start, end = map(_count_label, (count, first + 1, first + len(visible)))
    summary.caption(
        tr("1 matching row · Page 1 of 1", "1 registro encontrado · Página 1 de 1")
        if count == 1
        else tr(
            f"{total} matching rows · Showing {start} to {end} · Page {page} of {page_count}",
            f"{total} registros encontrados · Exibindo {start} a {end} · Página {page} de {page_count}",
        )
    )
    placeholder = tr("No value", "Sem valor")
    fields = visible[0] if full_sample else COLUMNS[dataset]
    labels = {field: _column_label(dataset, field) for field in fields}
    columns = {}
    for field, label in labels.items():
        # Use the bounded label vocabulary so filtering never resizes a column.
        header = field if full_sample and not is_pt() else label
        vocabulary = VALUE_LABELS_PT.get(field, {})
        values = vocabulary.values() if is_pt() else vocabulary.keys()
        longest = max(len(header), max(map(len, values), default=0))
        if field == EVENT_UID:
            longest = max(longest, EVENT_UID_LENGTH)
        width = max(MIN_COLUMN_WIDTH, HEADER_PADDING + HEADER_CHAR_WIDTH * longest)
        if field == NAME_FIELDS.get(dataset):
            width = max(width, NAME_COLUMN_WIDTH)
        if field in DATE_COLUMNS:
            width = max(width, DATE_COLUMN_WIDTH)
        columns[field if full_sample else label] = st.column_config.Column(header, width=width)
    if not full_sample:
        frame = [{labels[field]: _display_value(field, row[field]) for field in fields} for row in visible]
    elif is_pt():
        # Keep raw values for export and localize the display layer only.
        frame = pd.DataFrame(visible).style.format(
            {
                field: lambda value, field=field: _display_value(field, value)
                for field in fields
                if field in VALUE_LABELS_PT
            },
            na_rep=placeholder,
        )
    else:
        frame = visible
    if page_count > 1:
        # Leave room for the floating table toolbar below the page controls.
        st.space("small")
    st.dataframe(frame, hide_index=True, column_config=columns, placeholder=placeholder)
    return visible


def _show_schema(path: Path, dataset: str) -> None:
    with st.expander(tr("PostgreSQL schema", "Esquema PostgreSQL"), expanded=True):
        st.caption(
            tr(
                f"SQL definition for {dataset}, including column types and constraints.",
                f"Definição SQL de {dataset}, incluindo tipos de colunas e restrições.",
            )
        )
        st.code(explore_schema(path, dataset), language="sql")
        if dataset in (TRANSACTIONS, EVENTS):
            st.caption(
                tr(
                    "The simulator generates card fingerprints and hashes public invoice IDs for source references.",
                    "O simulador gera impressões digitais de cartões e "
                    "hashes dos IDs de faturas públicas como referências da fonte.",
                )
            )


def _inspect_record(rows: list[Row], dataset: str, key: str, on_ask: PrepareDraft) -> None:
    by_id = {row[ID]: row for row in rows}
    selected = st.selectbox(
        tr("Record to inspect", "Registro para inspeção"),
        list(by_id),
        index=None,
        key=f"{key}-inspect",
        placeholder=tr("Select a record", "Selecione um registro"),
        width=300,
    )
    if selected is None:
        return
    transaction_id = by_id[selected].get(TRANSACTION_ID)
    ids = [selected, transaction_id] if transaction_id else [selected]
    if dataset == FX:
        question = tr(
            f"What exchange rate was applied in {selected} for payment {transaction_id}?",
            f"Qual taxa de câmbio foi aplicada em {selected} para o pagamento {transaction_id}?",
        )
    else:
        reference = (
            tr(f"{selected} for payment {transaction_id}", f"{selected} do pagamento {transaction_id}")
            if transaction_id
            else selected
        )
        question = tr(
            f"What can you tell me about {RECORD_NAMES[dataset]} {reference}?",
            f"O que você pode me dizer sobre {RECORD_NAMES_PT[dataset]} {reference}?",
        )
    st.button(
        tr("Ask about this record", "Perguntar sobre este registro"),
        key=f"{key}-ask",
        on_click=on_ask,
        args=(question, ids),
    )


def _open_record(tabs_key: str, context: str, dataset: str, record_id: str) -> None:
    _clear_filters(f"{context}-{dataset}")
    st.session_state.update(
        {
            tabs_key: tr(RECORDS_TAB, RECORDS_TAB_PT),
            f"{context}-dataset": dataset,
            f"{context}-{dataset}-search": record_id,
            f"{context}-{dataset}-inspect": record_id,
        }
    )


def _inspect_event(rows: list[Row], context: str, tabs_key: str) -> None:
    by_id = {row[EVENT_ID]: row for row in rows}
    key = f"{context}-{EVENTS}"

    def label(event_id: int) -> str:
        row = by_id[event_id]
        return f"{event_id} · {_display_value(EVENT_TYPE, row[EVENT_TYPE])} · {row[AGGREGATE_ID]}"

    selected = st.selectbox(
        tr("Event to inspect", "Evento para inspeção"),
        list(by_id),
        index=None,
        format_func={event_id: label(event_id) for event_id in by_id}.__getitem__,
        key=localized_key(f"{key}-inspect"),
        placeholder=tr("Select an event", "Selecione um evento"),
        width=480,
    )
    if selected is None:
        return
    row = by_id[selected]
    for column, field in zip(st.columns([1, 2, 2]), (EVENT_ID, EVENT_TYPE, OCCURRED_AT), strict=True):
        column.caption(_column_label(EVENTS, field))
        column.text(str(_display_value(field, row[field])))
    for column, field in zip(st.columns(2), (AGGREGATE_ID, AGGREGATE_TYPE), strict=True):
        column.caption(_column_label(EVENTS, field))
        column.text(str(_display_value(field, row[field])))
    st.markdown(tr("**Event payload**", "**Dados do evento**"))
    st.json(row[PAYLOAD])
    dataset = AGGREGATE_DATASETS.get(row[AGGREGATE_TYPE])
    if dataset:
        st.button(
            tr(f"View {RECORD_NAMES[dataset]} record", f"Ver registro de {RECORD_NAMES_PT[dataset]}"),
            key=f"{key}-record",
            on_click=_open_record,
            args=(tabs_key, context, dataset, row[AGGREGATE_ID]),
        )


def render_explorer(
    path: Path,
    account_id: str,
    payment_id: str | None,
    on_ask: PrepareDraft | None,
    *,
    full_sample: bool = False,
) -> None:
    """Browse the ledger supplied by the caller and optionally prepare an account draft."""
    transactions = explore_rows(path, TRANSACTIONS, full_sample=full_sample)
    payments = sorted({row[ID] for row in transactions})
    all_data = ALL_SAMPLE_DATA if full_sample else ALL_ACCOUNT_DATA
    scope_column, results = st.columns([1, 2.7], gap="large")
    scope_column.subheader(tr("Filters", "Filtros"))
    dataset_column = scope_column
    key = localized_key(f"explorer-payment-{account_id}-{payment_id}")
    payment_index = 0
    if key not in st.session_state and payment_id in payments:
        payment_index = payments.index(payment_id) + 1
    selected_payment = scope_column.selectbox(
        tr("Payment scope", "Escopo de pagamento"),
        [all_data, *payments],
        format_func={
            all_data: tr(all_data, "Todos os dados da amostra" if full_sample else "Todos os dados da conta"),
            **{value: value for value in payments},
        }.__getitem__,
        index=payment_index,
        key=key,
    )
    scope = None if selected_payment == all_data else selected_payment
    context = f"explorer-{account_id}-{scope}"
    tabs_key = f"explorer-tabs-{account_id}"
    tab_labels = {
        RECORDS_TAB: tr(RECORDS_TAB, RECORDS_TAB_PT),
        RECORDS_TAB_PT: tr(RECORDS_TAB, RECORDS_TAB_PT),
        EVENTS_TAB: tr(EVENTS_TAB, EVENTS_TAB_PT),
        EVENTS_TAB_PT: tr(EVENTS_TAB, EVENTS_TAB_PT),
    }
    active_tab = st.session_state.get(tabs_key)
    if active_tab in tab_labels and tab_labels[active_tab] != active_tab:
        st.session_state[tabs_key] = tab_labels[active_tab]
    records, events = results.tabs(
        [tr(RECORDS_TAB, RECORDS_TAB_PT), tr(EVENTS_TAB, EVENTS_TAB_PT)], key=tabs_key, on_change="rerun"
    )
    if records.open:
        with records:
            labels = DATASET_LABELS_PT if is_pt() else DATASET_LABELS
            dataset = dataset_column.selectbox(
                tr("Record type", "Tipo de registro"),
                SAMPLE_RECORDS if full_sample else ACCOUNT_RECORDS,
                format_func=labels.__getitem__,
                key=localized_key(f"{context}-dataset"),
            )
            rows = (
                transactions
                if dataset == TRANSACTIONS and scope is None
                else explore_rows(path, dataset, scope, full_sample=full_sample)
            )
            key = f"{context}-{dataset}"
            with scope_column:
                filtered = _filtered(rows, dataset, key)
            visible = _show_rows(filtered, dataset, key, full_sample)
            if not visible:
                st.info(tr("No records match these filters.", "Nenhum registro corresponde a estes filtros."))
                st.button(
                    tr("Clear filters", "Limpar filtros"), key=f"{key}-clear", on_click=_clear_filters, args=(key,)
                )
            elif on_ask is not None and not full_sample:
                _inspect_record(visible, dataset, key, on_ask)
            if full_sample:
                _show_schema(path, dataset)
    if events.open:
        with events:
            key = f"{context}-{EVENTS}"
            with scope_column:
                filtered = _filtered(explore_rows(path, EVENTS, scope, full_sample=full_sample), EVENTS, key)
            visible = _show_rows(filtered, EVENTS, key, full_sample)
            if visible:
                _inspect_event(visible, context, tabs_key)
            else:
                st.info(tr("No events match these filters.", "Nenhum evento corresponde a estes filtros."))
                st.button(
                    tr("Clear filters", "Limpar filtros"), key=f"{key}-clear", on_click=_clear_filters, args=(key,)
                )
            if full_sample:
                _show_schema(path, EVENTS)
