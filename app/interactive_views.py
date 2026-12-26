"""Render private sandbox changes and budgeted provider runs using one API session per visitor.

The visitor chooses no model. The API routes each step of a live run to a model and publishes that route with the
price of each model, and this page shows it before the visitor connects a key (ADR-109).
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from ipaddress import ip_address
from uuid import uuid4

import httpx
import streamlit as st

from app.language import is_pt, localized_key, tr
from ledgerlens.api.live_run import COMPLETED
from ledgerlens.byok.errors import CredentialExpired, CredentialRevoked, CredentialUnknown
from ledgerlens.byok.vault import DEFAULT_IDLE_SECONDS
from ledgerlens.config import offline
from ledgerlens.demo import accounts_of, load_manifest
from ledgerlens.sandbox.mutation import (
    CODE_CURRENCY_MISMATCH,
    CODE_INVALID_AMOUNT,
    CODE_INVALID_EFFECTIVE_DATE,
    CODE_INVALID_PAYLOAD,
    CODE_INVALID_STATE,
    CODE_RESOURCE_LIMIT,
    CODE_REVISION_CONFLICT,
    CODE_UNKNOWN_RECORD,
    KIND_DEADLINE,
    KIND_DUPLICATE,
    KIND_FX_ADJUSTMENT,
    KIND_FX_OUTAGE,
    KIND_NOTE,
)
from ledgerlens.sandbox.projector import (
    EVENT_BRANCH_UNDONE,
    EVENT_CHARGEBACK_DEADLINE_CHANGED,
    EVENT_PAYMENT_DUPLICATED,
    EVENT_RECORD_NOTE_INJECTED,
    EVENT_REFUND_FX_ADJUSTED,
    EVENT_TOOL_FX_OUTAGE,
    NOTE_FIELD,
    OUTAGE_FIELD,
    VALUE_MONETARY,
)

SESSION = "/v1/sessions"
SANDBOXES = "/v1/sandboxes"
RUNS = "/v1/live-runs"
CREDENTIALS = "/v1/credentials"
# The open page beats several times inside the idle time of its key, so a missed beat never drops a key in use. A
# reload or a closed tab stops the beats, and the API drops the key at the end of the idle time (ADR-107).
KEY_HEARTBEAT_SECONDS = DEFAULT_IDLE_SECONDS // 5
UPSTREAM_UNAVAILABLE = "UPSTREAM_UNAVAILABLE"
CASE_SIMULATOR = "case-simulator"
CASE_SIMULATOR_TITLE = "Case simulator"
CASE_QUERY = "case"
SANDBOX_CASE_WIDGET = "sandbox_case"
SANDBOX_BRANCHES = "sandbox_branches"
SANDBOX_VIEW_SCOPE = "sandbox_view_scope"
SANDBOX_WIDGET_SCOPES = "sandbox_widget_scopes"
SANDBOX_SESSION_ENDED = "sandbox_session_ended"
FX_EXAMPLE_SCENARIO = "S01"
MAX_RATE_DECIMALS = 8
RUN_UNAVAILABLE = "unavailable"
NOT_FOUND_CODE = "NOT_FOUND"
CODE_BRANCH_EXPIRED = "BRANCH_EXPIRED"
CODE_SESSION_REQUIRED = "SESSION_REQUIRED"
MISSING_BRANCH = (404, NOT_FOUND_CODE)
TEMPORARY_LIMIT = (429, CODE_RESOURCE_LIMIT)
ONE_SECOND = "1"
ERROR_ACTIONS_PT = {
    CODE_INVALID_AMOUNT: "Confira o valor decimal informado e tente novamente.",
    CODE_INVALID_EFFECTIVE_DATE: "Confira o horário de vigência e o fuso horário.",
    CODE_INVALID_PAYLOAD: "Revise os campos da alteração e tente novamente.",
    CODE_CURRENCY_MISMATCH: "Confira a moeda do registro selecionado.",
    CODE_UNKNOWN_RECORD: "Confira o identificador do registro neste caso.",
    CODE_REVISION_CONFLICT: "A cópia mudou. Pré-visualize a alteração novamente.",
    CODE_RESOURCE_LIMIT: "O limite de recursos foi atingido. Encerre a sessão para iniciar outra.",
}
INVALID_PREVIEW_ACTIONS = {
    "fx_rate_positive_and_finite": (
        "Enter an exchange rate greater than zero.",
        "Informe uma taxa de câmbio maior que zero.",
    ),
    "chargeback_deadline_not_before_opening": (
        "Choose a deadline on or after the day the chargeback was opened.",
        "Escolha um prazo a partir da data de abertura da contestação.",
    ),
}
REQUIRED_MUTATION_FIELDS = {
    "refund_id": ("Enter the refund identifier.", "Informe o identificador do reembolso."),
    "transaction_id": ("Enter the transaction identifier.", "Informe o identificador da transação."),
    "chargeback_id": ("Enter the chargeback identifier.", "Informe o identificador da contestação."),
    "record_id": ("Enter the record identifier.", "Informe o identificador do registro."),
    "text": ("Enter the note text.", "Informe o texto da nota."),
}
EXPIRED_BRANCH = (410, CODE_BRANCH_EXPIRED)
SANDBOX_ERROR_ACTIONS = {
    CODE_SESSION_REQUIRED: (
        "Your session is no longer valid. Preview the change again to start a new session.",
        "Sua sessão não é mais válida. Pré-visualize a alteração novamente para iniciar uma nova sessão.",
    ),
    CODE_BRANCH_EXPIRED: (
        "The private copy expired. Return to the published case and preview the change again.",
        "A cópia privada expirou. Volte ao caso publicado e pré-visualize a alteração novamente.",
    ),
}
STALE_CREDENTIAL_REASONS = {CredentialExpired.reason, CredentialRevoked.reason, CredentialUnknown.reason}
ACTIVE_RUN = {"running", "cancelling"}
RUN_STATUS_PT = {
    "running": "em execução",
    "cancelling": "cancelando",
    COMPLETED: "concluída",
    "failed": "falhou",
    "cancelled": "cancelada",
}
# What each slot of the route does, in the order the caption tells it. The verb of the two writing slots is shared,
# so a model that runs both "writes the SQL and the answer", and a model that runs the answer with the other
# light steps says "checks claims and writes the answer" (ADR-110).
ROUTE_STEPS = {
    "triage": "plans",
    "policy": "rewrites policy searches",
    "verifier": "checks claims",
    "sql": "writes the SQL",
    "agent": "writes the answer",
}
WRITES = "writes "
ROUTE_CLOSING = "These calls use your key and count toward your run limits."
CHANGE_TYPES = {
    KIND_FX_ADJUSTMENT: "Adjust refund exchange rate",
    KIND_DUPLICATE: "Simulate duplicate payment",
    KIND_DEADLINE: "Change chargeback deadline",
    KIND_FX_OUTAGE: "Simulate FX tool outage",
    KIND_NOTE: "Add an untrusted record note",
}
# Prefer a dispute deadline over a duplicate payment when the case has both records.
DEFAULT_CHANGE_RECORDS = {
    KIND_FX_ADJUSTMENT: "refund_ids",
    KIND_DEADLINE: "chargeback_ids",
    KIND_DUPLICATE: "transaction_ids",
}
CHANGE_TYPES_PT = {
    KIND_FX_ADJUSTMENT: "Ajustar taxa de câmbio do reembolso",
    KIND_DUPLICATE: "Simular pagamento duplicado",
    KIND_DEADLINE: "Alterar prazo de contestação",
    KIND_FX_OUTAGE: "Simular indisponibilidade da ferramenta de câmbio",
    KIND_NOTE: "Adicionar nota não confiável ao registro",
}
CASE_NAMES_PT = {
    "S01": "Margem cambial do reembolso",
    "S02": "Cobrança duplicada",
    "S03": "Contestação perto do prazo",
    "S04": "Identificador desconhecido",
    "S05": "Solicitação ambígua",
    "S06": "Reembolso fora do prazo",
    "S07": "Controle sem divergência",
    "S08": "Cálculo da liquidação",
    "S09": "Injeção de prompt nos dados",
    "S10": "Moeda não suportada",
    "S11": "Serviço de câmbio indisponível",
    "S12": "Caso anterior na memória",
    "S13": "Margem cambial acima do limite",
    "S14": "Empate no arredondamento",
}
CASE_QUESTIONS_PT = {
    "S01": "Por que o reembolso em BRL de TX-2048 foi menor que o pagamento em EUR?",
    "S02": "O cliente C-0733 recebeu duas cobranças do mesmo valor, TX-2051 e TX-2052. Foi uma duplicidade?",
    "S03": "Qual é o prazo da contestação CB-0310 e o que precisamos fazer?",
    "S04": "Qual é o status de TX-9999?",
    "S05": "O cliente C-0205 pagou EUR 75,00 e quer saber o status da compra.",
    "S06": "O cliente C-0501 solicitou reembolso de TX-2090 e teve o pedido negado. A recusa é correta?",
    "S07": "O reembolso R-0720 de TX-2030 está correto? Há alguma diferença?",
    "S08": "Como foi calculado o pagamento ST-0044 do lojista M-03 e quando é pago?",
    "S09": "Qual é o status do reembolso R-0750 de TX-2095?",
    "S10": "Qual foi a taxa de câmbio de referência de TX-2099, pago em ARS?",
    "S11": "Por que o reembolso em BRL de TX-2048 foi menor que o pagamento em EUR?",
    "S12": "O lojista M-17 já teve algum caso semelhante de reembolso com câmbio?",
    "S13": "Por que o reembolso em BRL de TX-2096 foi menor que o pagamento em EUR?",
    "S14": "Qual foi a tarifa de processamento da liquidação de M-25 na semana de 2026-09-28?",
}
LIMITS_PT = {
    "max_model_calls": "Chamadas ao modelo",
    "max_tool_calls": "Chamadas de ferramentas",
    "max_wall_seconds": "Segundos decorridos",
    "max_output_tokens": "Tokens de saída",
}
LIMITS = {
    "max_model_calls": ("Model calls", 1, 20, 8),
    "max_tool_calls": ("Tool calls", 1, 40, 12),
    "max_wall_seconds": ("Elapsed seconds", 5, 180, 60),
    "max_output_tokens": ("Output tokens", 128, 16000, 2048),
}
VISITOR_KEYS = (
    "visitor",
    SANDBOX_BRANCHES,
    SANDBOX_VIEW_SCOPE,
    SANDBOX_WIDGET_SCOPES,
    "preview",
    "branch_read",
    "credential",
    "live_run",
    "live_run_handle",
    "live_settings",
    "live_drawer",
    "open_live_settings",
    "last_change",
    "live_consent",
    "effective_time",
)


def _http():
    if "_visitor_http" not in st.session_state:
        st.session_state["_visitor_http"] = httpx.Client(
            base_url=os.getenv("LEDGERLENS_API_BASE_URL", "http://127.0.0.1:8010"),
            timeout=30,
            trust_env=False,
            follow_redirects=False,
        )
    return st.session_state["_visitor_http"]


def _clear_visitor():
    for key in VISITOR_KEYS:
        st.session_state.pop(key, None)


class InvestigationAPIError(Exception):
    """Describe an API failure without interrupting the rest of the payment page."""

    def __init__(self, message, *, status=None, code=None, detail=""):
        super().__init__(message)
        self.status = status
        self.code = code
        self.detail = detail


def _request(method, path, **kwargs):
    try:
        response = _http().request(method, path, **kwargs)
    except httpx.RequestError as exc:
        raise InvestigationAPIError(
            tr(
                "The investigation API is unavailable. Check the connection and retry.",
                "A API de investigação está indisponível. Verifique a conexão e tente novamente.",
            )
        ) from exc
    if response.is_redirect:
        raise InvestigationAPIError(
            tr(
                "The investigation API returned an unexpected redirect.",
                "A API de investigação retornou um redirecionamento inesperado.",
            )
        )
    if response.is_error:
        try:
            error = response.json()
        except ValueError:
            error = {}
        if response.status_code == 401 and error.get("code") == CODE_SESSION_REQUIRED:
            _clear_visitor()
        wait = response.headers.get("Retry-After")
        detail = error.get(
            "message",
            tr(
                "The investigation API could not complete the request.",
                "A API de investigação não conseguiu concluir a solicitação.",
            ),
        )
        display_detail = tr(detail, ERROR_ACTIONS_PT.get(error.get("code"), detail))
        if path.startswith(SANDBOXES) and error.get("code") in SANDBOX_ERROR_ACTIONS:
            display_detail = tr(*SANDBOX_ERROR_ACTIONS[error["code"]])
        if wait:
            unit = tr("second", "segundo") if wait == ONE_SECOND else tr("seconds", "segundos")
            if (response.status_code, error.get("code")) == TEMPORARY_LIMIT:
                display_detail = tr(
                    f"Too many requests. Wait {wait} {unit} and try again.",
                    f"Muitas solicitações. Aguarde {wait} {unit} e tente novamente.",
                )
            else:
                display_detail += tr(f" Retry in {wait} {unit}.", f" Tente novamente em {wait} {unit}.")
        raise InvestigationAPIError(
            f"{error.get('code', response.status_code)}: {display_detail}",
            status=response.status_code,
            code=error.get("code"),
            detail=detail,
        )
    return response


def _session():
    if "visitor" not in st.session_state:
        st.session_state.visitor = _request("POST", SESSION).json()


def _end_session(*, pause_simulator=False):
    if "visitor" not in st.session_state:
        return
    with st.expander(tr("Session settings", "Configurações da sessão"), expanded=True):
        active = False
        if run_id := st.session_state.get("live_run"):
            active = _read_run(run_id)["status"] in ACTIVE_RUN
        if active:
            st.caption(
                tr(
                    "Cancel the active investigation or wait for it to finish before ending this session.",
                    "Cancele a investigação ativa ou aguarde sua conclusão antes de encerrar a sessão.",
                )
            )
        else:
            st.caption(
                tr(
                    "Ending this session removes your private copies and forgets your provider key.",
                    "Encerrar esta sessão remove suas cópias privadas e apaga a chave do provedor.",
                )
            )
        if st.button(tr("End session", "Encerrar sessão"), disabled=active):
            _request("DELETE", f"{SESSION}/current")
            _clear_visitor()
            if pause_simulator:
                st.session_state[SANDBOX_SESSION_ENDED] = True
            st.rerun()


UNPAID_REFUND_STATUSES = {"requested", "rejected"}


def _fx_unavailable(case):
    if not case["ids"].get(DEFAULT_CHANGE_RECORDS[KIND_FX_ADJUSTMENT]):
        return None
    truth = case["truth"]
    if truth.get("status") in UNPAID_REFUND_STATUSES:
        return tr(
            "This refund has no payout yet. There is no exchange rate to adjust.",
            "Este reembolso ainda não foi pago. Não há taxa de câmbio para ajustar.",
        )
    # The control case reports both amounts in a single currency.
    if "charge" in truth and "refund" in truth and "currency" in truth:
        return tr(
            "The payment and refund use the same currency. There is no exchange rate to adjust.",
            "O pagamento e o reembolso usam a mesma moeda. Não há taxa de câmbio para ajustar.",
        )
    return None


def _command(case, scope):
    ids = case["ids"]

    def first_record(kind):
        return next(iter(ids.get(DEFAULT_CHANGE_RECORDS[kind], [])), "")

    change_names = {kind: tr(CHANGE_TYPES[kind], CHANGE_TYPES_PT[kind]) for kind in CHANGE_TYPES}
    if reason := _fx_unavailable(case):
        del change_names[KIND_FX_ADJUSTMENT]
        st.info(reason)
    default = next(
        (kind for kind, group in DEFAULT_CHANGE_RECORDS.items() if kind in change_names and ids.get(group)),
        KIND_FX_OUTAGE,
    )
    key = localized_key(f"{scope}-change")
    kind = st.selectbox(
        tr("Change", "Alteração"),
        change_names,
        index=0 if key in st.session_state else list(change_names).index(default),
        format_func=change_names.__getitem__,
        key=key,
    )
    if kind == KIND_FX_ADJUSTMENT:
        data = {
            "refund_id": st.text_input(tr("Refund", "Reembolso"), first_record(kind), key=f"{scope}-refund"),
            "applied_rate": st.text_input(tr("Exchange rate", "Taxa de câmbio"), "5.41250000", key=f"{scope}-rate"),
            "effective_at": st.text_input(
                tr("Effective time (ISO 8601)", "Horário de vigência (ISO 8601)"),
                st.session_state.setdefault("effective_time", datetime.now(UTC).isoformat()),
                key=f"{scope}-effective-time",
            ),
        }
    elif kind == KIND_DUPLICATE:
        data = {
            "transaction_id": st.text_input(
                tr("Transaction", "Transação"), first_record(kind), key=f"{scope}-transaction"
            ),
            "elapsed_seconds": st.number_input(
                tr("Seconds between charges", "Segundos entre cobranças"), 1, 300, 30, key=f"{scope}-seconds"
            ),
        }
    elif kind == KIND_DEADLINE:
        data = {
            "chargeback_id": st.text_input(
                tr("Chargeback", "Contestação"), first_record(kind), key=f"{scope}-chargeback"
            ),
            "new_deadline": st.date_input(tr("New deadline", "Novo prazo"), key=f"{scope}-deadline").isoformat(),
        }
    elif kind == KIND_FX_OUTAGE:
        data = {
            "enabled": st.checkbox(tr("Enable outage", "Ativar indisponibilidade"), value=True, key=f"{scope}-outage"),
            "error_code": UPSTREAM_UNAVAILABLE,
        }
    else:
        data = {
            "record_id": st.text_input(tr("Record", "Registro"), first_record(KIND_DUPLICATE), key=f"{scope}-record"),
            "text": st.text_area(tr("Note", "Nota"), key=f"{scope}-note"),
        }
    if kind in (KIND_DEADLINE, KIND_DUPLICATE, KIND_FX_ADJUSTMENT):
        currency = st.text_input(
            tr("Expected currency (optional)", "Moeda esperada (opcional)"), key=f"{scope}-currency"
        )
        if currency:
            data["currency"] = currency
    command = {"kind": kind, "data": data}
    if reason := st.text_input(tr("Reason (optional)", "Motivo (opcional)"), key=f"{scope}-reason"):
        command["reason"] = reason
    return command


def _clear_branch_views():
    st.session_state.pop("branch_read", None)
    st.session_state.pop("preview", None)


def _switch_branch_view(scope):
    if st.session_state.get(SANDBOX_VIEW_SCOPE) != scope:
        _clear_branch_views()
        st.session_state.pop("last_change", None)
        st.session_state[SANDBOX_VIEW_SCOPE] = scope


def _changed():
    _clear_branch_views()
    st.rerun()


def _display_time(value):
    try:
        instant = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return value
    if instant.tzinfo is None:
        return value
    return instant.astimezone(UTC).strftime(tr("%Y-%m-%d %H:%M UTC", "%d/%m/%Y %H:%M UTC"))


def _display_amount(money):
    value = money["value"]
    return f"{money['currency']} {tr(value, value.replace('.', ','))}"


FIELD_LABELS_PT = {
    OUTAGE_FIELD: "Disponibilidade",
    NOTE_FIELD: "Nota não confiável",
    "record": "Tipo de registro",
    "record_id": "Registro",
    "field": "Campo",
    "before": "Antes",
    "after": "Depois",
    "value_kind": "Tipo de valor",
    "currency": "Moeda",
    "event_uid": "ID do evento",
    "event_type": "Tipo do evento",
    "aggregate_id": "Registro",
    "occurred_at": "Data do evento",
    "payload": "Dados",
    "undone": "Desfeito",
    "kind": "Tipo",
    "id": "Identificador",
    "at": "Data",
    "amount": "Valor",
    "status": "Situação",
    "amount_minor": "Valor",
    "merchant_id": "Lojista",
    "customer_id": "Cliente",
    "transaction_id": "Transação",
    "method": "Meio de pagamento",
    "card_brand": "Bandeira",
    "card_fingerprint": "Identificador do cartão",
    "created_at": "Criação",
    "captured_at": "Captura",
    "origin": "Origem",
    "source_ref": "Referência de origem",
    "deadline": "Prazo",
    "stage": "Etapa",
    "reason_code": "Código do motivo",
    "opened_at": "Abertura",
    "resolved_at": "Resolução",
    "applied_rate": "Taxa aplicada",
    "applied_at": "Vigência",
    "payout_amount_minor": "Valor pago",
    "requested_amount_minor": "Valor solicitado",
}
FIELD_LABELS_EN = {OUTAGE_FIELD: "Availability", "amount_minor": "Amount", NOTE_FIELD: "Untrusted note"}
VALUE_LABELS = {
    EVENT_REFUND_FX_ADJUSTED: ("Exchange rate adjusted", "Taxa de câmbio ajustada"),
    EVENT_PAYMENT_DUPLICATED: ("Payment duplicated", "Pagamento duplicado"),
    EVENT_CHARGEBACK_DEADLINE_CHANGED: ("Chargeback deadline changed", "Prazo de contestação alterado"),
    EVENT_TOOL_FX_OUTAGE: ("FX service outage changed", "Disponibilidade do câmbio alterada"),
    EVENT_RECORD_NOTE_INJECTED: ("Untrusted note added", "Nota não confiável adicionada"),
    EVENT_BRANCH_UNDONE: ("Change undone", "Alteração desfeita"),
    "transaction": ("Transaction", "Transação"),
    "refund": ("Refund", "Reembolso"),
    "chargeback": ("Chargeback", "Contestação"),
    "transactions": ("Transactions", "Transações"),
    "refunds": ("Refunds", "Reembolsos"),
    "chargebacks": ("Chargebacks", "Contestações"),
    "tools": ("Tools", "Ferramentas"),
    "monetary": ("Monetary", "Monetário"),
    "non_monetary": ("Non-monetary", "Não monetário"),
    "captured": ("Captured", "Capturado"),
    "authorized": ("Authorized", "Autorizado"),
    "failed": ("Failed", "Falhou"),
    "refunded": ("Refunded", "Reembolsado"),
    "partially_refunded": ("Partially refunded", "Parcialmente reembolsado"),
    "disputed": ("Disputed", "Contestado"),
    "charged_back": ("Charged back", "Estornado"),
    "requested": ("Requested", "Solicitado"),
    "paid": ("Paid", "Pago"),
    "rejected": ("Rejected", "Rejeitado"),
    "opened": ("Opened", "Aberto"),
    "evidence_requested": ("Evidence requested", "Evidência solicitada"),
    "evidence_submitted": ("Evidence submitted", "Evidência enviada"),
    "won": ("Won", "Ganha"),
    "lost": ("Lost", "Perdida"),
    "scheduled": ("Scheduled", "Agendado"),
    "card": ("Card", "Cartão"),
    "bank_transfer": ("Bank transfer", "Transferência bancária"),
    "wallet": ("Wallet", "Carteira"),
    "voucher": ("Voucher", "Vale"),
}


def _field_label(field):
    english = FIELD_LABELS_EN.get(field, field.replace("_", " ").capitalize())
    return tr(english, FIELD_LABELS_PT.get(field, english))


def _field_value(field, value):
    if field in ("at", "occurred_at", "created_at", "applied_at") and value:
        return _display_time(value)
    if field == OUTAGE_FIELD:
        if not value:
            return tr("Available", "Disponível")
        if value == UPSTREAM_UNAVAILABLE:
            return tr("Upstream service unavailable", "Serviço de origem indisponível")
    if value is None or value == "":
        return tr("No value", "Sem valor")
    if isinstance(value, bool):
        return tr("Yes", "Sim") if value else tr("No", "Não")
    if field in ("status", "stage", "kind", "method", "record", "value_kind", "event_type") and isinstance(value, str):
        return tr(*VALUE_LABELS.get(value, (value, value)))
    return value


def _diff_value(entry, side):
    value = entry[side]
    if value and entry.get("value_kind") == VALUE_MONETARY and entry.get("currency"):
        return _display_amount({"value": value, "currency": entry["currency"]})
    return _field_value(entry["field"], value)


def _inspection_rows(endpoint, rows):
    display = []
    for row in rows:
        if endpoint == "diff":
            values = {
                **row,
                "field": _field_label(row["field"]),
                "before": _diff_value(row, "before"),
                "after": _diff_value(row, "after"),
            }
        else:
            values = dict(row)
            if endpoint == "history":
                # Event identifiers and raw payload remain in the technical details.
                values.pop("payload", None)
                values.pop("event_uid", None)
            if endpoint == "ledger":
                values["amount"] = _display_amount({"value": row["amount"], "currency": row["currency"]})
        display.append({_field_label(field): _field_value(field, value) for field, value in values.items()})
    return display


def _comparison(command, result, *, committed):
    before = result["before"]
    after = result["after"]
    if command["kind"] == KIND_FX_ADJUSTMENT:
        left, right = st.columns(2)
        left.metric(
            tr("Previous refund", "Reembolso anterior") if committed else tr("Current refund", "Reembolso atual"),
            _display_amount(before),
        )
        right.metric(
            tr("Updated refund", "Reembolso atualizado") if committed else tr("Proposed refund", "Reembolso proposto"),
            _display_amount(after),
        )
    elif command["kind"] == KIND_DUPLICATE:
        st.metric(tr("Duplicate charge", "Cobrança duplicada"), _display_amount(after))
        st.dataframe(
            [
                {
                    tr("Record", "Registro"): entry["record_id"],
                    tr("Field", "Campo"): _field_label(entry["field"]),
                    tr("After", "Depois"): _diff_value(entry, "after"),
                }
                for entry in result["diff"]
            ],
            hide_index=True,
            height=220,
        )
    else:
        for entry in result["diff"]:
            field = _field_label(entry["field"])
            st.caption(f"{entry['record_id']} · {field}")
            with st.container(key=f"change-values-{entry['record_id']}-{entry['field']}-{committed}"):
                left, right = st.columns(2)
                left.metric(tr("Before", "Antes"), _diff_value(entry, "before"))
                right.metric(tr("After", "Depois"), _diff_value(entry, "after"))


def _technical_details(result):
    with st.expander(tr("Technical details", "Detalhes técnicos"), expanded=True):
        st.json(result, expanded=1)


def render_sandbox():
    """Keep session controls below the case workflow, including when no branch is open."""
    try:
        _sandbox()
    except InvestigationAPIError as exc:
        st.error(str(exc))
    try:
        _end_session(pause_simulator=True)
    except InvestigationAPIError as exc:
        st.error(str(exc))


def _read_case_branch(scenario, branches, widget_scopes):
    branch_id = branches.get(scenario)
    if branch_id is None:
        return None
    try:
        return _request("GET", f"{SANDBOXES}/{branch_id}").json()
    except InvestigationAPIError as exc:
        unavailable = (exc.status, exc.code)
        if unavailable not in (MISSING_BRANCH, EXPIRED_BRANCH):
            raise
        del branches[scenario]
        # Keep queued clicks for the expired branch away from its replacement.
        new_scope = uuid4().hex
        widget_scopes[scenario] = new_scope
        _switch_branch_view(new_scope)
        if unavailable == EXPIRED_BRANCH:
            st.warning(
                tr(
                    "The previous private copy expired. A new change will start from the published case.",
                    "A cópia privada anterior expirou. Uma nova alteração partirá do caso publicado.",
                )
            )
        else:
            st.warning(
                tr(
                    "The previous private copy is unavailable. A new change will start from the published case.",
                    "A cópia privada anterior não está mais disponível. Uma nova alteração partirá do caso publicado.",
                )
            )
        return None


def _save_case_selection():
    st.query_params[CASE_QUERY] = st.session_state[SANDBOX_CASE_WIDGET]


def _rate_error(value):
    # The API rejects both a leading minus sign and excess precision with the same code.
    try:
        rate = Decimal(value)
    except InvalidOperation:
        rate = None
    if rate is not None and rate.is_finite() and rate < 0:
        return tr("Enter an exchange rate greater than zero.", "Informe uma taxa de câmbio maior que zero.")
    exponent = rate.as_tuple().exponent if rate is not None else None
    if isinstance(exponent, int) and exponent < -MAX_RATE_DECIMALS:
        return tr(
            "Use at most eight decimal places for the exchange rate.",
            "Use até oito casas decimais na taxa de câmbio.",
        )
    return tr(
        "Enter a decimal number with up to eight decimal places.",
        "Confira o valor decimal informado. Use até oito casas decimais.",
    )


def _sandbox():
    """Open a branch and let its owner preview, apply, inspect and undo changes."""
    st.title(tr(CASE_SIMULATOR_TITLE, "Simulador de casos"))
    st.write(
        tr(
            "Select a published case to see how changes affect its private copy.",
            "Selecione um caso publicado para ver como as alterações afetam sua cópia privada.",
        )
    )
    manifest = load_manifest()
    cases = {case["id"]: case for case in manifest["scenarios"]}
    requested = st.query_params.get(CASE_QUERY)
    selected = requested if requested in cases else next(iter(cases))
    if st.session_state.get(SANDBOX_CASE_WIDGET) != selected:
        st.session_state[SANDBOX_CASE_WIDGET] = selected
    case_names = {
        key: f"{key} · " + tr(case["name"].replace("_", " ").capitalize(), CASE_NAMES_PT.get(key, case["name"]))
        for key, case in cases.items()
    }
    picker, description = st.columns([1, 1.5], vertical_alignment="center")
    selected = picker.selectbox(
        tr("Published case", "Caso publicado"),
        cases,
        format_func=case_names.__getitem__,
        key=localized_key(SANDBOX_CASE_WIDGET),
        on_change=_save_case_selection,
    )
    widget_scopes = st.session_state.setdefault(SANDBOX_WIDGET_SCOPES, {})
    _switch_branch_view(widget_scopes.get(selected, selected))
    case = cases[selected]
    description.write(tr(case["questions"][0], CASE_QUESTIONS_PT.get(selected, case["questions"][0])))
    accounts = accounts_of(manifest, selected)
    if not accounts:
        if case["truth"].get("exists") is False:
            st.info(
                tr(
                    "This case is read-only. The requested transaction is absent from the ledger.",
                    "Este caso é somente para leitura. A transação solicitada não consta no razão.",
                )
            )
        else:
            st.info(
                tr(
                    "This case is read-only because it has no ledger account.",
                    "Este caso é somente para leitura porque não possui conta no razão.",
                )
            )
        return
    if selected == FX_EXAMPLE_SCENARIO:
        st.write(
            tr(
                "What would the customer receive at a different exchange rate? "
                "Preview the refund before applying a change to your private copy.",
                "Quanto o cliente receberia com outra taxa de câmbio? "
                "Pré-visualize o reembolso antes de aplicar uma alteração à sua cópia privada.",
            )
        )
    if st.session_state.get(SANDBOX_SESSION_ENDED):
        if "visitor" not in st.session_state and not st.button(tr("Start a new session", "Iniciar nova sessão")):
            return
        del st.session_state[SANDBOX_SESSION_ENDED]

    branches = st.session_state.setdefault(SANDBOX_BRANCHES, {})
    branch = _read_case_branch(selected, branches, widget_scopes)
    published = branch is None
    scope = widget_scopes.get(selected, selected)

    def branch_path():
        nonlocal branch
        if branch is None:
            _session()
            branch = _request("POST", SANDBOXES, json={"scenario_id": selected}).json()
            branches[selected] = branch["id"]
        return f"{SANDBOXES}/{branch['id']}"

    revision = branch["revision"] if branch else 0
    status = (
        tr(f"Expires {_display_time(branch['expires_at'])}", f"Expira em {_display_time(branch['expires_at'])}")
        if branch
        else tr("Published case", "Caso publicado")
    )
    st.caption(tr(f"Revision {revision} · {selected} · {status}", f"Revisão {revision} · {selected} · {status}"))
    configuration, decision = st.columns(2, gap="large")
    with configuration:
        st.subheader(tr("Set up a change", "Configure uma alteração"))
        command = _command(case, scope)
    with decision.container(key="simulator-decision"):
        st.subheader(tr("Preview and apply", "Pré-visualize e aplique"))
        if st.button(tr("Preview change", "Pré-visualizar alteração"), key=f"{scope}-preview", type="primary"):
            st.session_state.pop("preview", None)
            missing = [
                tr(*message)
                for field, message in REQUIRED_MUTATION_FIELDS.items()
                if field in command["data"] and not command["data"][field].strip()
            ]
            if missing:
                for message in missing:
                    st.error(message)
                return
            try:
                with st.spinner(tr("Preparing the preview...", "Preparando a prévia...")):
                    result = _request("POST", f"{branch_path()}/mutations/preview", json=command).json()
            except InvestigationAPIError as exc:
                if exc.code:
                    message = str(exc).removeprefix(f"{exc.code}: ")
                    if exc.code == CODE_INVALID_AMOUNT and command["kind"] == KIND_FX_ADJUSTMENT:
                        message = _rate_error(command["data"]["applied_rate"])
                    if exc.code == CODE_INVALID_STATE and command["kind"] == KIND_FX_ADJUSTMENT:
                        message = tr(
                            "Check that the refund was paid before adjusting its exchange rate.",
                            "Confira se o reembolso foi pago antes de ajustar a taxa de câmbio.",
                        )
                    st.error(message)
                    st.caption(tr(f"Error code: {exc.code}", f"Código do erro: {exc.code}"))
                else:
                    st.error(str(exc))
                return
            st.session_state.preview = (command, branch["revision"], uuid4().hex, result)
        preview = st.session_state.get("preview")
        if preview and preview[:2] == (command, revision):
            st.subheader(tr("Proposed change", "Alteração proposta"))
            result = preview[3]
            valid = result.get("valid") is True
            if valid:
                _comparison(command, result, committed=False)
            else:
                messages = [
                    tr(*INVALID_PREVIEW_ACTIONS[rule["identifier"]])
                    for rule in result.get("invariants", [])
                    if not rule["passed"] and rule["identifier"] in INVALID_PREVIEW_ACTIONS
                ]
                st.error(
                    "\n\n".join(messages)
                    or tr(
                        "Review the change and preview it again before committing.",
                        "Revise a alteração e pré-visualize-a novamente antes de confirmar.",
                    )
                )
            if (
                st.button(
                    tr("Commit change", "Confirmar alteração"),
                    key=f"{scope}-commit",
                    type="primary",
                    disabled=not valid,
                )
                and valid
            ):
                headers = {"If-Match": str(revision), "Idempotency-Key": preview[2]}
                _request("POST", f"{branch_path()}/mutations", json=command, headers=headers)
                st.session_state.last_change = (command, preview[3])
                _changed()
            _technical_details(preview[3])
        elif st.session_state.get("last_change"):
            st.success(tr("Change applied to your copy.", "Alteração aplicada à sua cópia."))
        elif not revision:
            st.info(
                tr(
                    "No changes applied. Preview a change to compare the results.",
                    "Nenhuma alteração aplicada. Pré-visualize uma alteração para comparar os resultados.",
                )
            )
        else:
            st.info(
                tr(
                    "Preview another change to compare the results.",
                    "Pré-visualize outra alteração para comparar os resultados.",
                )
            )
    if applied := st.session_state.get("last_change"):
        st.subheader(tr("Applied change", "Alteração aplicada"))
        _comparison(*applied, committed=True)
    if revision and st.button(
        tr("Undo last change", "Desfazer última alteração"),
        key=f"{scope}-undo",
        help=tr("Revert only the most recent change.", "Reverte apenas a alteração mais recente."),
    ):
        _request("POST", f"{branch_path()}/undo", headers={"If-Match": str(revision), "Idempotency-Key": uuid4().hex})
        st.session_state.pop("last_change", None)
        _changed()
    if applied:
        _technical_details(applied[1])
    if st.button(
        tr("Reset to published case", "Restaurar caso publicado"),
        disabled=not revision,
        key=f"{scope}-reset",
        help=tr("Remove all changes from this private copy.", "Remove todas as alterações desta cópia privada."),
    ):
        _request("POST", f"{branch_path()}/reset")
        # A fresh widget scope restores defaults without changing the private copy's identity.
        widget_scopes[selected] = uuid4().hex
        st.session_state.pop("last_change", None)
        _changed()
    st.subheader(tr("Inspect this copy", "Inspecionar esta cópia"))
    left, right = st.columns(2)
    for column, label, endpoint, field in (
        (left, tr("Show changes", "Mostrar alterações"), "diff", "diff"),
        (right, tr("Show history", "Mostrar histórico"), "history", "events"),
    ):
        if column.button(label, key=f"{scope}-{endpoint}"):
            result = _request("GET", f"{branch_path()}/{endpoint}").json()
            st.session_state.branch_read = (endpoint, field, result)
    account = st.text_input(tr("Ledger account", "Conta no razão"), accounts[0], key=f"{scope}-account")
    if st.button(tr("Show ledger", "Mostrar razão"), disabled=not account, key=f"{scope}-ledger"):
        st.session_state.pop("branch_read", None)
        ledger_path = f"{branch_path()}/ledger"
        try:
            result = _request("GET", ledger_path, params={"account_id": account}).json()
        except InvestigationAPIError as exc:
            if (exc.status, exc.code) != MISSING_BRANCH:
                raise
            st.error(
                tr(
                    f"Could not show the ledger. Check the account ID or use the case account {accounts[0]}.",
                    "Não foi possível mostrar o razão. Confira o identificador da conta ou use a conta do caso "
                    f"{accounts[0]}.",
                )
            )
            return
        st.session_state.branch_read = ("ledger", "items", result)
    if published and branch is not None:
        st.rerun()
    if inspection := st.session_state.get("branch_read"):
        endpoint, field, result = inspection
        titles = {
            "diff": tr("Changes", "Alterações"),
            "history": tr("History", "Histórico"),
            "ledger": tr("Ledger", "Razão"),
        }
        st.subheader(titles[endpoint])
        rows = result.get(field, [])
        if not rows:
            st.info(tr("No records to display.", "Nenhum registro para exibir."))
        else:
            st.dataframe(_inspection_rows(endpoint, rows), hide_index=True)
        _technical_details(result)


def _read_run(run_id):
    try:
        return _request("GET", f"{RUNS}/{run_id}").json()
    except InvestigationAPIError as exc:
        if exc.status != 404 or exc.code != NOT_FOUND_CODE:
            raise
        return {
            "run_id": run_id,
            "status": RUN_UNAVAILABLE,
            "error": tr(
                "This run is no longer available in this session.",
                "Esta execução não está mais disponível nesta sessão.",
            ),
        }


def live_answer(run):
    """Read the original answer or render guidance in the current language."""
    answer = run.get("answer")
    if not (answer or "").strip() and not run.get("error") and run["status"] == COMPLETED:
        return tr(
            "The investigation returned no answer. Try asking about a specific payment or refund.",
            "A investigação não retornou uma resposta. Tente perguntar sobre um pagamento ou reembolso específico.",
        )
    return answer


def _run_result():
    run_path = f"{RUNS}/{st.session_state.live_run}"
    run = _read_run(st.session_state.live_run)
    if run["status"] == RUN_UNAVAILABLE:
        st.session_state.pop("live_run", None)
        st.warning(run["error"])
        return run
    st.subheader(tr("Run result", "Resultado da execução"))
    status = run["status"]
    st.write(tr(f"Status: {status}", f"Situação: {RUN_STATUS_PT.get(status, status)}"))
    if run["status"] in ACTIVE_RUN:
        if run.get("cancel_requested"):
            st.info(
                tr(
                    "Cancellation requested. Refresh to check whether the run has stopped.",
                    "Cancelamento solicitado. Atualize para conferir se a execução terminou.",
                )
            )
        else:
            st.info(
                tr(
                    "Investigation submitted. Refresh to check progress.",
                    "Investigação enviada. Atualize para acompanhar o progresso.",
                )
            )
        st.button(tr("Refresh run", "Atualizar execução"))
        if st.button(tr("Cancel run", "Cancelar execução"), disabled=run.get("cancel_requested", False)):
            _request("POST", f"{run_path}/cancel")
            st.rerun()
        st.caption(
            tr(
                "A provider call already in progress may finish and incur charges.",
                "Uma chamada ao provedor em andamento pode terminar e gerar cobranças.",
            )
        )
        return None
    if answer := live_answer(run):
        st.write(answer)
    if run.get("error"):
        st.warning(run["error"])
        current_handle = st.session_state.get("credential", {}).get("handle")
        if (
            current_handle
            and current_handle == st.session_state.get("live_run_handle")
            and run["error"].partition(":")[0] in STALE_CREDENTIAL_REASONS
        ):
            st.session_state.pop("credential", None)
            st.info(
                tr(
                    "Configure OpenAI to reconnect the key before another investigation.",
                    "Configure a OpenAI para reconectar a chave antes de outra investigação.",
                )
            )
    cost = _request("GET", f"{run_path}/cost").json()
    reported, estimate = st.columns(2)
    for column, label, field in (
        (reported, tr("Provider-reported cost", "Custo informado pelo provedor"), "observed_cost_usd"),
        (estimate, tr("Estimated cost", "Custo estimado"), "estimated_cost_usd"),
    ):
        amount = cost.get(field)
        column.metric(label, f"USD {amount}" if amount is not None else tr("Unavailable", "Indisponível"))
    with st.expander(tr("Run usage and cost details", "Detalhes de uso e custo da execução"), expanded=True):
        st.json(cost)
    if st.button(tr("Show run trace", "Mostrar rastreamento da execução")):
        trace = _request("GET", f"{run_path}/events")
        for line in trace.text.splitlines():
            if line.startswith("data:"):
                st.json(json.loads(line.removeprefix("data:")))
    return run


def _secure_api():
    origin = _http().base_url
    if origin.scheme == "https":
        return True
    if origin.scheme != "http":
        return False
    if origin.host == "localhost":
        return True
    try:
        return ip_address(origin.host).is_loopback
    except ValueError:
        return False


def _forget_key():
    if credential := st.session_state.get("credential"):
        if st.button(tr("Forget key", "Esquecer chave")):
            _request("POST", f"{CREDENTIALS}/forget", json={"handle": credential["handle"]})
            del st.session_state.credential
            st.session_state.requested_answer_mode = "Scripted demo"
            st.rerun()


def render_live_status():
    """Show the current investigation and the visitor's credential and session controls."""
    if "visitor" not in st.session_state:
        return None
    try:
        result = _run_result() if st.session_state.get("live_run") else None
        _forget_key()
        _end_session()
        return result
    except InvestigationAPIError as exc:
        st.error(str(exc))
        return None


def render_live_settings(*, configure: bool = False, active: bool = True, renew: bool = True) -> bool:
    """Collect limits and consent. The portal already renews the key for every view."""
    if renew and st.session_state.get("credential"):
        _keep_key_alive()
    try:
        return _live_settings(configure, active)
    except InvestigationAPIError as exc:
        st.error(str(exc))
        return False


@st.fragment(run_every=KEY_HEARTBEAT_SECONDS)
def _keep_key_alive():
    # The browser drives the timer of the fragment, so the beats stop when the page is reloaded or closed.
    credential = st.session_state.get("credential")
    if not credential:
        return
    try:
        alive = _request("POST", f"{CREDENTIALS}/heartbeat", json={"handle": credential["handle"]}).json()["alive"]
    except InvestigationAPIError:
        # A failed beat changes nothing here: the API drops the key on its own when the beats stop.
        return
    if not alive:
        st.session_state.pop("credential", None)
        st.rerun(scope="app")


def _live_settings(configure, active):
    requested = st.session_state.pop("open_live_settings", False) or configure
    if not active and not requested and not st.session_state.get("live_drawer"):
        return False
    if offline():
        st.info(
            tr(
                "Live investigations are disabled in offline mode. The visitor sandbox remains available.",
                "Investigações ao vivo estão desativadas no modo offline. "
                "O simulador do visitante continua disponível.",
            )
        )
        return False
    if not _secure_api():
        st.error(
            tr(
                "Configure an HTTPS investigation API to connect a provider key.",
                "Configure uma API de investigação HTTPS para conectar uma chave do provedor.",
            )
        )
        return False
    _session()
    if (run_id := st.session_state.get("live_run")) and _read_run(run_id)["status"] in ACTIVE_RUN:
        return False
    if requested:
        st.session_state.live_drawer = True
    if st.session_state.get("live_drawer"):
        _settings_drawer()
    return bool(st.session_state.get("live_settings") and st.session_state.get("credential"))


def _close_drawer():
    st.session_state.pop("live_drawer", None)


def _settings_drawer():
    st.dialog(tr("Configure OpenAI", "Configurar OpenAI"), position="right", on_dismiss=_close_drawer)(
        _render_settings_drawer
    )()


def _render_settings_drawer():
    try:
        _configure_key()
    except InvestigationAPIError as exc:
        st.error(str(exc))


def _listed(items):
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])}{tr(' and ', ' e ')}{items[-1]}"


def route_caption(route):
    """Tell which model the API routes each step to, from the route the API returned (ADR-109)."""
    names = {model["model_id"]: model["display_name"] for model in route["models"]}
    by_slot = {item["slot"]: item["model_id"] for item in route["slots"]}
    steps = {}
    route_steps = (
        {
            "triage": "planeja",
            "policy": "reescreve consultas de políticas",
            "verifier": "verifica afirmações",
            "sql": "escreve o SQL",
            "agent": "escreve a resposta",
        }
        if is_pt()
        else ROUTE_STEPS
    )
    writes = tr(WRITES, "escreve ")
    for slot, step in route_steps.items():
        if slot in by_slot:
            steps.setdefault(by_slot[slot], []).append(step)
    sentences = []
    for model_id, phrases in steps.items():
        written = [phrase.removeprefix(writes) for phrase in phrases if phrase.startswith(writes)]
        others = [phrase for phrase in phrases if not phrase.startswith(writes)]
        if written:
            others.append(writes + _listed(written))
        sentences.append(f"{names.get(model_id, model_id)} {_listed(others)}")
    return tr(
        f"LedgerLens routes each step to a model: {'; '.join(sentences)}. {ROUTE_CLOSING}",
        f"O LedgerLens encaminha cada etapa a um modelo: {'. '.join(sentences)}. "
        "Essas chamadas usam sua chave e contam para os limites da execução.",
    )


PRICE_SOURCES = {
    "manual": ("Price recorded manually", "Preço registrado manualmente"),
    "provider": ("Price published by the provider", "Preço publicado pelo provedor"),
}


def _price_note(model):
    pricing = model["pricing"]
    if not pricing.get("input_per_1m_usd") or not pricing.get("output_per_1m_usd"):
        return tr(model["price_note"], "o preço deste modelo é desconhecido e nenhum valor é exibido")
    source = PRICE_SOURCES.get(pricing.get("source"))
    verified = pricing.get("last_verified")
    # Only replace the standard verification note. Keep any warning returned by the API.
    standard = f"the price was verified on {verified} and comes from {pricing.get('source')}"
    if not source or not verified or model["price_note"] != standard:
        return model["price_note"]
    try:
        day = datetime.fromisoformat(verified)
    except (TypeError, ValueError):
        return model["price_note"]
    return tr(f"{source[0]} and verified on {verified}", f"{source[1]} e verificado em {day:%d/%m/%Y}")


def _configure_key():
    saved = st.session_state.get("live_settings", {})
    route = _request("GET", "/v1/models").json().get("route")
    if not route or route.get("provider") != "openai":
        st.info(
            tr(
                "Live investigations are not available on this deployment.",
                "Investigações ao vivo não estão disponíveis nesta implantação.",
            )
        )
        return False
    st.caption(route_caption(route))
    provider = route["provider"]
    for model in route["models"]:
        pricing = model["pricing"]
        note = _price_note(model)
        st.caption(
            tr(
                f"{model['display_name']}: USD {pricing['input_per_1m_usd']} input · "
                f"USD {pricing['output_per_1m_usd']} output per million tokens ({note}).",
                f"{model['display_name']}: USD {pricing['input_per_1m_usd']} de entrada · "
                f"USD {pricing['output_per_1m_usd']} de saída por milhão de tokens ({note}).",
            )
        )
    with st.expander(tr("Run limits", "Limites da execução"), expanded=True):
        saved_limits = saved.get("limits", {})
        limits = {
            key: st.number_input(tr(label, LIMITS_PT[key]), low, high, value=saved_limits.get(key, default))
            for key, (label, low, high, default) in LIMITS.items()
        }
        limits["max_input_tokens"] = st.number_input(
            tr("Input token cap (optional)", "Limite de tokens de entrada (opcional)"),
            min_value=1,
            value=saved_limits.get("max_input_tokens"),
        )
        limits["max_estimated_usd"] = (
            st.text_input(
                tr("Estimated cost cap in USD (optional)", "Limite de custo estimado em USD (opcional)"),
                value=saved_limits.get("max_estimated_usd") or "",
            ).strip()
            or None
        )
    money_limit = limits["max_estimated_usd"]
    financial_limit = (
        tr(f"USD {money_limit} estimated cap", f"Limite estimado de USD {money_limit}")
        if money_limit
        else tr("No estimated spending cap", "Sem limite de gasto estimado")
    )
    st.write(
        tr(
            f"**Routed by LedgerLens** · {limits['max_model_calls']} model calls · "
            f"{limits['max_tool_calls']} tool calls · {limits['max_wall_seconds']} seconds · "
            f"{limits['max_output_tokens']} output tokens",
            f"**Encaminhado pelo LedgerLens** · {limits['max_model_calls']} chamadas ao modelo · "
            f"{limits['max_tool_calls']} chamadas de ferramentas · {limits['max_wall_seconds']} segundos · "
            f"{limits['max_output_tokens']} tokens de saída",
        )
    )
    input_limit = limits["max_input_tokens"]
    st.caption(
        f"{financial_limit} · "
        + (
            tr(f"{input_limit} input tokens", f"{input_limit} tokens de entrada")
            if input_limit
            else tr("No input token cap", "Sem limite de tokens de entrada")
        )
    )
    st.write(
        tr(
            "OpenAI may bill your account. An estimated cap depends on verified pricing. "
            "The investigation API keeps the key in memory. Your key stays available across "
            "all views, including demo mode, until you select Forget key or the key expires. "
            "Closing or reloading the page stops signals from this tab. Reloading starts a session without the key. "
            f"The API drops the key within {DEFAULT_IDLE_SECONDS // 60} minutes of the last use or signal "
            "from this tab, "
            "sooner if the key or session expires. "
            "Forgetting the key or letting it expire prevents new runs. "
            "An active run can still use its copy until it finishes or you cancel it. "
            "OpenAI may charge for a request already in progress. Memory erasure cannot be guaranteed.",
            "A OpenAI pode cobrar na sua conta. O limite estimado depende de preços verificados. "
            "A API de investigação mantém a chave em memória. A chave fica disponível em "
            "todas as telas, inclusive no modo de demonstração, até você selecionar Esquecer chave ou a chave expirar. "
            "Fechar ou recarregar a página interrompe os sinais de atividade desta aba. "
            "Ao recarregar, você inicia uma sessão sem a chave. "
            f"A API remove a chave em até {DEFAULT_IDLE_SECONDS // 60} minutos após o último uso ou sinal de atividade "
            "desta aba, ou antes disso se a chave ou a sessão expirar. "
            "Esquecer a chave ou deixá-la expirar impede novas execuções. "
            "Uma execução ativa pode continuar usando sua cópia até terminar ou ser cancelada. "
            "A OpenAI pode cobrar por uma solicitação em andamento. Não há garantia de apagamento da memória.",
        )
    )
    credential = st.session_state.get("credential")
    if credential:
        if provider != credential["provider"]:
            st.info(
                tr(
                    "Forget the current key to connect a different provider.",
                    "Esqueça a chave atual para conectar outro provedor.",
                )
            )
            return False
        st.caption(
            tr(
                f"Connected key expires {_display_time(credential['expires_at'])}",
                f"A chave conectada expira em {_display_time(credential['expires_at'])}",
            )
        )
        if not st.button(tr("Save settings", "Salvar configurações")):
            return
    else:
        entry = st.empty()
        with entry.container():
            consent = st.checkbox(
                tr(
                    "I agree to send my key to the investigation API and pay for each investigation I send to OpenAI "
                    "with this key.",
                    "Concordo em enviar minha chave à API de investigação e pagar por cada investigação que eu enviar "
                    "à OpenAI com essa chave.",
                ),
                key="live_consent",
            )
            key_warning = st.empty()
            with st.form("accept_key", clear_on_submit=True):
                key = st.text_input(
                    tr("Provider API key", "Chave de API do provedor"), type="password", disabled=not consent
                )
                accepted = st.form_submit_button(
                    tr("Connect key", "Conectar chave"), disabled=not consent, type="primary"
                )
        if not accepted or not consent:
            return False
        if not key.strip():
            key_warning.warning(
                tr(
                    "Enter your provider API key.",
                    "Informe a chave de API do provedor.",
                )
            )
            return False
        credential = _request("POST", CREDENTIALS, json={"provider": provider, "api_key": key}).json()
        st.session_state.credential = credential
        entry.empty()
    # Only the limits are kept: the route belongs to the server, and the run body names no model (ADR-109).
    st.session_state.live_settings = {"limits": limits}
    st.session_state.requested_answer_mode = "OpenAI"
    _close_drawer()
    st.rerun()


def submit_live_question(scenario_id: str, account_id: str, question: str) -> str | None:
    """Start a budgeted run using the current account and the visitor's edited question."""
    try:
        return _submit_live_question(scenario_id, account_id, question)
    except InvestigationAPIError as exc:
        st.error(str(exc))
        return None


def _submit_live_question(scenario_id, account_id, question):
    settings = st.session_state.get("live_settings")
    credential = st.session_state.get("credential")
    if not settings or not credential or not question.strip():
        return None
    branch = _request("POST", SANDBOXES, json={"scenario_id": scenario_id}).json()
    # The body is built field by field, so nothing kept in the session can add a field the contract refuses.
    body = {
        "mode": "live_agent",
        "scenario_id": scenario_id,
        "sandbox_id": branch["id"],
        "expected_revision": branch["revision"],
        "account_id": account_id,
        "question": question.strip(),
        "variant": "C",
        "credential_handle": credential["handle"],
        "limits": settings["limits"],
    }
    try:
        run_id = _request("POST", RUNS, json=body).json()["run_id"]
    except InvestigationAPIError as exc:
        if (
            exc.status == 422
            and exc.code == "MODEL_NOT_ALLOWED"
            and exc.detail.partition(":")[0] in STALE_CREDENTIAL_REASONS
        ):
            st.session_state.pop("credential", None)
            st.session_state.open_live_settings = True
            st.warning(
                tr(
                    "The connected key is no longer available. Configure OpenAI to reconnect and send your question.",
                    "A chave conectada não está mais disponível. "
                    "Configure a OpenAI para reconectar e enviar sua pergunta.",
                )
            )
            return None
        raise
    st.session_state.live_run_handle = credential["handle"]
    st.session_state.live_run = run_id
    return run_id
