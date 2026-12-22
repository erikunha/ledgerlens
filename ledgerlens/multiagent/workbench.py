"""Bind local read tools and independent evidence resolution to one authorized ledger snapshot."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Any, Literal

from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, ConfigDict, Field

from ledgerlens.ledger import CHARGEBACKS, EVENTS, FX, REFUNDS, SETTLEMENT_ID, SETTLEMENTS, TRANSACTIONS, TX_ID
from ledgerlens.multiagent.ledger_backend import LedgerBackendError, LedgerReader, LedgerSnapshot, read_postgres_ledger
from ledgerlens.multiagent.locale_data import matches, policy_applies, text
from ledgerlens.multiagent.policy_backend import PgvectorPolicyIndex, PolicyBackendError, PolicySearch
from ledgerlens.multiagent.profile import CaseFixture, PolicyChunk, Profile
from ledgerlens.schemas import Evidence, EvidenceSource, ToolName
from ledgerlens.tools.calculator import CalcError, compute
from ledgerlens.tools.envelope import error, ok
from ledgerlens.tools.sql import major_amount

QUERY_LEDGER = "query_ledger"
GET_LEDGER_RECORD = "get_ledger_record"
SEARCH_POLICIES = "search_policies"
GET_REFERENCE_FX = "get_reference_fx"
CALCULATE = "calculate"
RECALL_CASES = "recall_cases"
FX_GAP_BREAKDOWN = "fx_gap_breakdown"
PAYMENT_REFUND_DIFFERENCE = "payment_refund_difference"
ORIGINAL_CHARGE_AMOUNT = "original_charge_amount"
CONVERTED_AMOUNT = "converted_amount"
_TRANSACTION = "transaction"
_SETTLEMENT = "settlement"
_EVENTS = "events"
APPLIED_CHARGE = "charge"
_APPLIED_REFUND = "refund"
_PAID_REFUND = "paid"
_PERCENTAGE_KEY = "markup_pct"
_SQL_SOURCE = "sql"
_API_LOCATOR = "api"
_POLICY_SOURCE = "policy"
_FX_SOURCE = "fx"
_CALC_SOURCE = "calc"
_CASE_SOURCE = "case"
_CURRENCY_CODE = r"^[A-Z]{3}$"
_ISO_DATE = r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$"
_TERM = re.compile(r"\w+(?:-\w+)*")
FX_UNAVAILABLE = "FX_UNAVAILABLE"
_FX_UNAVAILABLE_LOCATOR = "unavailable"
_FX_PROVIDER = "Frankfurter"
_FX_AUTHORITY = "ECB"


class WorkbenchError(ValueError):
    """The requested case or resource cannot be opened in the current scope."""


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class _QueryInput(_Input):
    transaction_id: str | None = Field(default=None, pattern=TX_ID)


class _RecordInput(_Input):
    id: str = Field(min_length=1, max_length=16)
    kind: Literal["transaction", "settlement", "events"] = _TRANSACTION


class _PolicyInput(_Input):
    query: str = Field(min_length=1, max_length=2000)
    k: int = Field(default=4, ge=1, le=12)


class _FxInput(_Input):
    from_currency: str = Field(pattern=_CURRENCY_CODE)
    to_currency: str = Field(pattern=_CURRENCY_CODE)
    date: str = Field(pattern=_ISO_DATE)


class _CalculationInput(_Input):
    operation: Literal["fx_gap_breakdown", "payment_refund_difference", "original_charge_amount"]
    transaction_id: str = Field(pattern=TX_ID)


class _RecallInput(_Input):
    query: str = Field(min_length=1, max_length=2000)
    k: int = Field(default=3, ge=1, le=8)


def _tool(name: ToolName, locale: str, function: Callable, schema: type[_Input]) -> BaseTool:
    def invalid_input(_exc: Exception) -> str:
        return json.dumps(error("INVALID_INPUT", text("invalid_input", locale), False), ensure_ascii=False)

    return StructuredTool.from_function(
        name=name,
        description=text(name, locale),
        func=function,
        args_schema=schema,
        handle_validation_error=invalid_input,
    )


def _json_content(data: Mapping[str, Any]) -> str:
    return json.dumps(dict(data), ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _money(row: dict[str, Any]) -> dict[str, Any]:
    suffix = "_minor"
    major = {key.removesuffix(suffix): major_amount(value) for key, value in row.items() if key.endswith(suffix)}
    return {**row, **major}


def evidence_version(profile: Profile, account_id: str, case_id: str | None) -> str:
    """Bind ledger evidence to the profile and account used by the investigator."""
    source = _json_content({"profile": profile.identity, "account": account_id, "case": case_id})
    return hashlib.sha256(source.encode()).hexdigest()


class Workbench:
    """One authenticated account snapshot, usable by synchronous graph workers."""

    def __init__(
        self,
        profile: Profile,
        case: CaseFixture | None,
        question: str,
        account_id: str,
        ledger: LedgerSnapshot,
        policy_search: PolicySearch,
        policy_resolve: Callable[[str], PolicyChunk | None],
    ) -> None:
        self.question = question
        self.locale = profile.language
        self.case_id = case.case_id if case else None
        self.account_id = account_id
        self.evidence_version = evidence_version(profile, account_id, self.case_id)
        self._policy_search = policy_search
        self._policy_resolve = policy_resolve
        self._profile = profile
        self._missing_fx = case.missing_fx if case else None
        self._ledger = ledger
        self._closed = False
        self.tools: Mapping[str, BaseTool] = MappingProxyType(
            {
                QUERY_LEDGER: _tool(QUERY_LEDGER, self.locale, self._query_ledger, _QueryInput),
                GET_LEDGER_RECORD: _tool(GET_LEDGER_RECORD, self.locale, self._get_ledger_record, _RecordInput),
                SEARCH_POLICIES: _tool(SEARCH_POLICIES, self.locale, self._search_policies, _PolicyInput),
                GET_REFERENCE_FX: _tool(GET_REFERENCE_FX, self.locale, self._get_reference_fx, _FxInput),
                CALCULATE: _tool(CALCULATE, self.locale, self._calculate, _CalculationInput),
                RECALL_CASES: _tool(RECALL_CASES, self.locale, self._recall_cases, _RecallInput),
            }
        )

    def __enter__(self) -> Workbench:
        self._require_open()
        return self

    def __exit__(self, *_args: Any) -> None:
        self.close()

    def close(self) -> None:
        """Invalidate the scope after all tool calls finish."""
        self._closed = True

    def _require_open(self) -> None:
        if self._closed:
            raise WorkbenchError(text("workbench_closed", self.locale))

    def _transactions(self, transaction_id: str | None = None) -> list[dict[str, Any]]:
        return [_money(row) for row in self._ledger.rows(TRANSACTIONS, transaction_id)]

    def _query_ledger(self, transaction_id: str | None = None) -> dict[str, Any]:
        self._require_open()
        rows = self._transactions(transaction_id)
        if transaction_id is not None and not rows:
            return error("NOT_FOUND", text("source_not_found", self.locale), False)
        return ok([f"{_SQL_SOURCE}:{_TRANSACTION}:{row['id']}" for row in rows], {"rows": rows})

    def _record(self, kind: str, record_id: str) -> dict[str, Any] | None:
        if kind == _SETTLEMENT and re.fullmatch(SETTLEMENT_ID, record_id):
            settlements = self._ledger.rows(SETTLEMENTS, record_id)
            if settlements:
                return {"settlement": _money(settlements[0])}
        if not re.fullmatch(TX_ID, record_id):
            return None
        if kind == _EVENTS:
            events = self._ledger.rows(EVENTS, record_id)
            if events:
                return {"aggregate_id": record_id, "events": events}
        if kind == _TRANSACTION:
            transactions = self._transactions(record_id)
            if transactions:
                return {
                    "transaction": transactions[0],
                    "refunds": [_money(row) for row in self._ledger.rows(REFUNDS, record_id)],
                    "fx_applied": list(reversed(self._ledger.rows(FX, record_id))),
                    "chargebacks": [_money(row) for row in self._ledger.rows(CHARGEBACKS, record_id)],
                }
        return None

    def _get_ledger_record(self, id: str, kind: str = _TRANSACTION) -> dict[str, Any]:
        self._require_open()
        data = self._record(kind, id)
        if data is None:
            return error("NOT_FOUND", text("source_not_found", self.locale), False)
        return ok([f"{_API_LOCATOR}:{kind}:{id}"], data)

    def _search_policies(self, query: str, k: int = 4) -> dict[str, Any]:
        self._require_open()
        explicit_subject = matches("policy", query, self.locale)
        try:
            ids = list(self._policy_search(query, k))
            if len(ids) > k or len(set(ids)) != len(ids) or any(key not in self._profile.policies for key in ids):
                raise ValueError("invalid_policy_ids")
        except Exception:
            return error("POLICY_UNAVAILABLE", text("policy_unavailable", self.locale), True)
        if explicit_subject:
            ids = [key for key in ids if policy_applies(query, self._profile.policies[key].model_dump(), self.locale)]
        results = [self._profile.policies[key].model_dump() for key in ids]
        return ok([f"{_POLICY_SOURCE}:{key}" for key in ids], {"results": results})

    def _get_reference_fx(self, from_currency: str, to_currency: str, date: str) -> dict[str, Any]:
        self._require_open()
        key = f"{from_currency}:{to_currency}:{date}"
        quote = self._profile.quotes.get(key)
        if quote is None or key == self._missing_fx:
            response = error(FX_UNAVAILABLE, text("quote_unavailable", self.locale), False)
            if self._fx_unavailability(from_currency, to_currency, date) is not None:
                response["evidence_ids"] = [f"{_FX_SOURCE}:{_FX_UNAVAILABLE_LOCATOR}:{key}"]
            return response
        data = {**quote.model_dump(), "requested_date": date, "unit": f"{to_currency}/{from_currency}"}
        return ok([f"{_FX_SOURCE}:{key}"], data)

    def _fx_unavailability(self, from_currency: str, to_currency: str, date: str) -> dict[str, Any] | None:
        key = f"{from_currency}:{to_currency}:{date}"
        quote = self._profile.quotes.get(key)
        if key != self._missing_fx or quote is None:
            return None
        return {
            "availability": _FX_UNAVAILABLE_LOCATOR,
            "from_currency": from_currency,
            "to_currency": to_currency,
            "date": date,
            "source": quote.source,
            "provider": _FX_PROVIDER,
            "authority": _FX_AUTHORITY,
        }

    def _calculation(self, operation: str, transaction_id: str) -> dict[str, Any]:
        record = self._record(_TRANSACTION, transaction_id)
        if record is None:
            return error("NOT_FOUND", text("source_not_found", self.locale), False)
        transaction = record["transaction"]
        charges = [fx for fx in record["fx_applied"] if fx["kind"] == APPLIED_CHARGE]
        if operation == ORIGINAL_CHARGE_AMOUNT:
            return self._original_charge(transaction, charges)
        refunds = [refund for refund in record["refunds"] if refund["status"] == _PAID_REFUND]
        if len(refunds) != 1 or len(charges) != 1:
            return error("CALCULATION_UNAVAILABLE", text("calculation_unavailable", self.locale), False)
        refund, charge = refunds[0], charges[0]
        currency = refund["payout_currency"]
        original_currency = transaction["currency"]
        if (charge["from_currency"], charge["to_currency"], refund["requested_currency"]) != (
            original_currency,
            currency,
            original_currency,
        ) or refund["payout_amount"] is None:
            return error("CALCULATION_UNAVAILABLE", text("calculation_unavailable", self.locale), False)
        source_ids = [f"{_API_LOCATOR}:{_TRANSACTION}:{transaction_id}"]
        try:
            if operation == PAYMENT_REFUND_DIFFERENCE:
                inputs = {"amount": transaction["amount"], "rate": charge["applied_rate"]}
                charged, charge_formula = compute("convert", inputs)
                inputs = {**inputs, "payout": refund["payout_amount"]}
                gap, gap_formula = compute("difference", {"a": charged, "b": refund["payout_amount"]})
                result = {"charge": charged, "refund": refund["payout_amount"], "gap": gap}
                formula = f"{charge_formula}; {gap_formula}"
            else:
                applied = next((fx for fx in record["fx_applied"] if fx["id"] == refund["fx_applied_id"]), None)
                if (
                    applied is None
                    or applied["kind"] != _APPLIED_REFUND
                    or (applied["from_currency"], applied["to_currency"]) != (original_currency, currency)
                    or applied["refund_id"] != refund["id"]
                    or refund["requested_amount"] != transaction["amount"]
                ):
                    return error("CALCULATION_UNAVAILABLE", text("calculation_unavailable", self.locale), False)
                refund_day = datetime.fromisoformat(applied["applied_at"]).astimezone(UTC).date()
                quote = self._get_reference_fx(original_currency, currency, refund_day.isoformat())
                if not quote["ok"]:
                    return error(FX_UNAVAILABLE, text("quote_unavailable", self.locale), False)
                source_ids.extend(quote["evidence_ids"])
                inputs = {
                    "units": transaction["amount"],
                    "charge_rate": charge["applied_rate"],
                    "refund_reference_rate": quote["data"]["rate"],
                    "refund_applied_rate": applied["applied_rate"],
                }
                result, formula = compute(FX_GAP_BREAKDOWN, inputs)
                if result["refund"] != refund["payout_amount"]:
                    return error("CALCULATION_UNAVAILABLE", text("calculation_unavailable", self.locale), False)
        except (CalcError, ValueError):
            return error("CALCULATION_UNAVAILABLE", text("calculation_unavailable", self.locale), False)
        try:
            resolved_at = datetime.fromisoformat(refund["resolved_at"]) if refund["resolved_at"] else None
        except ValueError:
            resolved_at = None
        # A payout day needs an explicit offset. Missing dates still allow an undated comparison.
        refund_date = resolved_at.astimezone(UTC).date().isoformat() if resolved_at and resolved_at.tzinfo else None
        return ok(
            [f"{_CALC_SOURCE}:{operation}:{transaction_id}"],
            {
                "transaction_id": transaction_id,
                "operation": operation,
                "result": result,
                "units": {key: "%" if key == _PERCENTAGE_KEY else currency for key in result},
                "inputs": inputs,
                "source_ids": source_ids,
                "formula": formula,
                "date": refund_date,
                "original_currency": original_currency,
            },
        )

    def _original_charge(self, transaction: dict, charges: list[dict]) -> dict[str, Any]:
        unavailable = error("CALCULATION_UNAVAILABLE", text("calculation_unavailable", self.locale), False)
        if len(charges) != 1:
            return unavailable
        (charge,) = charges
        captured = transaction["captured_at"]
        currency = charge["to_currency"]
        original_currency = transaction["currency"]
        if (
            not captured or charge["applied_at"] != captured
            or charge["from_currency"] != original_currency or currency == original_currency
        ):
            return unavailable
        inputs = {"amount": transaction["amount"], "rate": charge["applied_rate"]}
        try:
            amount, formula = compute("convert", inputs)
        except (CalcError, ValueError):
            return unavailable
        transaction_id = transaction["id"]
        return ok(
            [f"{_CALC_SOURCE}:{ORIGINAL_CHARGE_AMOUNT}:{transaction_id}"],
            {
                "transaction_id": transaction_id,
                "operation": ORIGINAL_CHARGE_AMOUNT,
                "result": {CONVERTED_AMOUNT: amount},
                "units": {CONVERTED_AMOUNT: currency},
                "inputs": inputs,
                "source_ids": [f"{_API_LOCATOR}:{_TRANSACTION}:{transaction_id}"],
                "formula": formula,
                "date": captured[:10],
            },
        )

    def _calculate(self, operation: str, transaction_id: str) -> dict[str, Any]:
        self._require_open()
        return self._calculation(operation, transaction_id)

    def _case_source(self, case: CaseFixture | None) -> dict[str, str] | None:
        if case is None or case.account_id != self.account_id:
            return None
        return {"case_id": case.case_id, "question": case.question}

    def _recall_cases(self, query: str, k: int = 3) -> dict[str, Any]:
        self._require_open()
        terms = set(_TERM.findall(query.casefold()))
        ranked = sorted(
            (-len(terms.intersection(_TERM.findall(case.question.casefold()))), case.case_id)
            for case in self._profile.cases.values()
            if case.account_id == self.account_id
        )
        ids = [case_id for score, case_id in ranked if score < 0][:k]
        results = [self._case_source(self._profile.cases[key]) for key in ids]
        return ok([f"{_CASE_SOURCE}:{key}" for key in ids], {"results": results})

    def resolve(self, evidence_id: str) -> Evidence | None:
        """Re-read a canonical evidence locator in this scope without requiring a prior tool call."""
        self._require_open()
        source, _, key = evidence_id.partition(":")
        data: dict[str, Any] | None = None
        source_type: EvidenceSource
        tool: ToolName
        if source == _SQL_SOURCE:
            prefix, _, transaction_id = key.partition(":")
            if prefix == _TRANSACTION and re.fullmatch(TX_ID, transaction_id):
                rows = self._transactions(transaction_id)
                data = rows[0] if rows else None
            source_type, tool = _SQL_SOURCE, QUERY_LEDGER
        elif source == _API_LOCATOR:
            kind, _, record_id = key.partition(":")
            data = self._record(kind, record_id)
            source_type, tool = "ledger_api", GET_LEDGER_RECORD
        elif source == _POLICY_SOURCE:
            try:
                policy = self._policy_resolve(key)
            except PolicyBackendError:
                return None
            data = policy.model_dump() if policy else None
            source_type, tool = _POLICY_SOURCE, SEARCH_POLICIES
        elif source == _FX_SOURCE:
            parts = key.split(":")
            if len(parts) == 3:
                response = self._get_reference_fx(*parts)
                data = response.get("data")
            elif len(parts) == 4 and parts[0] == _FX_UNAVAILABLE_LOCATOR:
                data = self._fx_unavailability(*parts[1:])
            source_type, tool = _FX_SOURCE, GET_REFERENCE_FX
        elif source == _CALC_SOURCE:
            operation, _, transaction_id = key.partition(":")
            if (
                operation in (FX_GAP_BREAKDOWN, PAYMENT_REFUND_DIFFERENCE, ORIGINAL_CHARGE_AMOUNT)
                and re.fullmatch(TX_ID, transaction_id)
            ):
                data = self._calculation(operation, transaction_id).get("data")
            source_type, tool = _CALC_SOURCE, CALCULATE
        elif source == _CASE_SOURCE:
            data = self._case_source(self._profile.cases.get(key))
            source_type, tool = _CASE_SOURCE, RECALL_CASES
        else:
            return None
        if data is None:
            return None
        content = _json_content(data)
        content_hash = hashlib.sha256(content.encode()).hexdigest()
        return Evidence(
            id=evidence_id,
            source_type=source_type,
            tool=tool,
            content=content,
            ref=f"ledgerlens:{self.evidence_version}/{evidence_id}#sha256={content_hash}",
            retrieved_at=datetime.now(UTC),
        )


def resolve_workbench_scope(
    profile: Profile, *, case_id: str | None, account_id: str | None
) -> tuple[CaseFixture | None, str]:
    """Valida a conta e o caso vigentes com os metadados do perfil."""
    case = profile.cases.get(case_id) if case_id is not None else None
    if case_id is not None and case is None:
        raise WorkbenchError(text("scope_unavailable", profile.language))
    if case is not None:
        if account_id is not None and account_id != case.account_id:
            raise WorkbenchError(text("scope_unavailable", profile.language))
        account_id = case.account_id
    if account_id is None or account_id not in profile.accounts:
        raise WorkbenchError(text("scope_unavailable", profile.language))
    return case, account_id


def open_workbench(
    profile: Profile,
    case_id: str | None = None,
    question: str | None = None,
    account_id: str | None = None,
    *,
    ledger_reader: LedgerReader = read_postgres_ledger,
    policy_search: PolicySearch | None = None,
) -> Workbench:
    """Open a PostgreSQL-backed investigation under the supplied service account."""
    case, account_id = resolve_workbench_scope(profile, case_id=case_id, account_id=account_id)
    if case is not None and question is None:
        question = case.question
    if question is None or not question.strip():
        raise WorkbenchError(text("question_required", profile.language))
    try:
        ledger = ledger_reader(profile, account_id)
    except LedgerBackendError:
        raise WorkbenchError(text("ledger_unavailable", profile.language)) from None
    if policy_search is None:
        index = PgvectorPolicyIndex.from_environment(profile)
        return Workbench(profile, case, question, account_id, ledger, index.search, index.resolve)
    return Workbench(profile, case, question, account_id, ledger, policy_search, profile.policies.get)
