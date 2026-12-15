"""Render canonical statements from typed evidence for independent verification."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Sequence, Set
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation

from ledgerlens.multiagent.locale_data import (
    DEFAULT_LOCALE,
    has_unrecognized_currency,
    matches,
    policy_applies,
    reasoning_locale,
    refund_currency_scope,
    requested_currencies,
    requested_day,
    text,
)
from ledgerlens.multiagent.profile import FX_FIXTURE_SOURCE
from ledgerlens.multiagent.workbench import (
    CONVERTED_AMOUNT,
    FX_GAP_BREAKDOWN,
    ORIGINAL_CHARGE_AMOUNT,
    PAYMENT_REFUND_DIFFERENCE,
)
from ledgerlens.schemas import Claim, Evidence, NumericClaim

STATUS_FACT = "status_fact"
STATUS_QUESTION = "status"
AMOUNT_QUESTION = "original_amount"
ORIGINAL_AMOUNT_FACT = "original_amount_fact"
LEDGER_SOURCE_TYPES = frozenset({"sql", "ledger_api"})
REFUND_GAP = "gap"
_FIELDS = ("charge", "refund", REFUND_GAP, "rate_move", "markup", "markup_pct")
_REFUND_CALCULATIONS = frozenset({FX_GAP_BREAKDOWN, PAYMENT_REFUND_DIFFERENCE})
_POLICY = "policy"
_RATE_LABELS = {"charge": "applied_charge_fact", "refund": "applied_refund_fact"}
CALCULATION_SOURCE = "calc"
CALCULATION_SOURCE_IDS = "source_ids"
_OPERATION = "operation"
_FX_SOURCE = "fx"
_FX_REFERENCE_PREFIX = f"{_FX_SOURCE}:"
_FX_OUTAGE_PREFIX = f"{_FX_REFERENCE_PREFIX}unavailable:"
_EVENTS_PREFIX = "api:events:"
_TX = re.compile(r"\bTX-\d+\b", re.I)
_EVENT_STATUS = {
    "payment.authorized": "authorized",
    "payment.captured": "captured",
    "payment.failed": "failed",
    "payment.refunded": "refunded",
    "payment.partially_refunded": "partially_refunded",
    "chargeback.opened": "disputed",
    "chargeback.won": "captured",
    "chargeback.lost": "charged_back",
}
_CALC_FIELDS = {
    FX_GAP_BREAKDOWN: _FIELDS,
    PAYMENT_REFUND_DIFFERENCE: _FIELDS,
    ORIGINAL_CHARGE_AMOUNT: (CONVERTED_AMOUNT,),
}


def _data(evidence: Evidence) -> dict:
    try:
        data = json.loads(evidence.content)
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _decimal(raw: object) -> Decimal | None:
    if not isinstance(raw, str):
        return None
    try:
        value = Decimal(raw)
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def _iso_unit(unit: object) -> bool:
    return isinstance(unit, str) and len(unit) == 3 and unit.isascii() and unit.isalpha() and unit.isupper()


def _number(value: Decimal, locale: str) -> str:
    return format(value, "f").replace(".", reasoning_locale(locale)["decimal_separator"])


def transaction_facts(evidence: Evidence, *, locale: str = DEFAULT_LOCALE) -> dict[str, str]:
    """Render named facts derivable from the source's transaction row."""
    if evidence.source_type not in LEDGER_SOURCE_TYPES:
        return {}
    data = _data(evidence)
    row = data.get("transaction", data)
    if not isinstance(row, dict) or not row.get("id"):
        return {}
    tx_id = row["id"]
    facts = {}
    if status := row.get("status"):
        label = reasoning_locale(locale)["statuses"].get(status, status)
        facts[STATUS_FACT] = text(STATUS_FACT, locale, id=tx_id, status=label)
    amount = _decimal(row.get("amount"))
    unit = row.get("currency")
    timestamp = row.get("captured_at") or row.get("created_at")
    if amount is not None and _iso_unit(unit) and timestamp:
        facts[ORIGINAL_AMOUNT_FACT] = text(
            ORIGINAL_AMOUNT_FACT, locale, id=tx_id, amount=_number(amount, locale), unit=unit, date=timestamp[:10]
        )
    if merchant := row.get("merchant_id"):
        facts["merchant_fact"] = text("merchant_fact", locale, id=tx_id, merchant=merchant)
    return facts


def _event_time(value: str) -> datetime:
    instant = datetime.fromisoformat(value)
    if instant.tzinfo is None:
        raise ValueError("The event timestamp has no offset")
    return instant.astimezone(UTC)


def historical_status(evidence: Evidence, on: date, *, locale: str = DEFAULT_LOCALE) -> str | None:
    """Use the last payment-status transition through the requested UTC day."""
    if evidence.source_type not in LEDGER_SOURCE_TYPES or not evidence.id.startswith(_EVENTS_PREFIX):
        return None
    data = _data(evidence)
    tx_id = data.get("aggregate_id")
    if tx_id != evidence.id.removeprefix(_EVENTS_PREFIX):
        return None
    try:
        events = sorted(
            (_event_time(event["occurred_at"]), event["event_id"], event["type"])
            for event in data.get("events", [])
        )
    except (KeyError, TypeError, ValueError):
        return None
    if not events or not events[0][0].date() <= on <= events[-1][0].date():
        return None
    for instant, _, event_type in reversed(events):
        if instant.date() <= on and event_type in _EVENT_STATUS:
            status = _EVENT_STATUS[event_type]
            return text("historical_status_fact", locale, id=tx_id, date=on.isoformat(),
                        status=reasoning_locale(locale)["statuses"].get(status, status))
    return None


def calculation_quote_ids(evidence: Iterable[Evidence]) -> set[str]:
    """Return the reference quotes used by a source-backed FX calculation."""
    quote_ids: set[str] = set()
    for source in evidence:
        if source.source_type == CALCULATION_SOURCE:
            data = _data(source)
            if data.get(_OPERATION) == FX_GAP_BREAKDOWN:
                quote_ids.update(
                    ref for ref in data.get(CALCULATION_SOURCE_IDS, ()) if ref.startswith(_FX_REFERENCE_PREFIX)
                )
    return quote_ids


def source_claims(
    evidence: Evidence,
    start: int = 1,
    *,
    locale: str = DEFAULT_LOCALE,
    status_on: date | None = None,
    dated_status: bool = False,
    quote_ids: Set[str] = frozenset(),
) -> list[Claim]:
    """Render only values carried by the source with their units and citations."""
    data = _data(evidence)
    claims: list[Claim] = []

    def add(value: str, kind: str = "fact", numeric: NumericClaim | None = None) -> None:
        claims.append(
            Claim(id=f"CL{start + len(claims)}", text=value, kind=kind, evidence_ids=[evidence.id], numeric=numeric)
        )

    operation = data.get(_OPERATION)
    if evidence.source_type == CALCULATION_SOURCE and operation in _CALC_FIELDS:
        tx_id = data.get("transaction_id")
        for field in _CALC_FIELDS[operation]:
            amount = _decimal(data.get("result", {}).get(field))
            unit = data.get("units", {}).get(field)
            if not tx_id or amount is None or not (unit == "%" or _iso_unit(unit)):
                continue
            add(
                f"{text(field, locale)} ({tx_id}): {_number(amount, locale)} {unit}.",
                "numeric",
                NumericClaim(expected=amount, unit=unit, tolerance=Decimal("0"), calc_evidence_id=evidence.id),
            )
    elif evidence.source_type in LEDGER_SOURCE_TYPES:
        if status_on and (status := historical_status(evidence, status_on, locale=locale)):
            add(status)
        for kind, fact in transaction_facts(evidence, locale=locale).items():
            if kind != STATUS_FACT or not dated_status:
                add(fact)
        row = data.get("transaction", data)
        if isinstance(row, dict) and row.get("id"):
            refund_ids = {refund.get("fx_applied_id") for refund in data.get("refunds", []) if isinstance(refund, dict)}
            for rate in data.get("fx_applied", []):
                kind = rate.get("kind")
                if kind not in _RATE_LABELS or (kind == "refund" and rate.get("id") not in refund_ids):
                    continue
                applied = _decimal(rate.get("applied_rate"))
                origin, target, timestamp = (rate.get(key) for key in ("from_currency", "to_currency", "applied_at"))
                if applied is not None and _iso_unit(origin) and _iso_unit(target) and timestamp:
                    add(
                        text(
                            _RATE_LABELS[kind],
                            locale,
                            id=row["id"],
                            rate=_number(applied, locale),
                            unit=f"{target}/{origin}",
                            date=timestamp[:10],
                        )
                    )
    elif evidence.source_type == _FX_SOURCE and evidence.id.startswith(_FX_OUTAGE_PREFIX):
        date, origin, target, provider = (data.get(key) for key in ("date", "from_currency", "to_currency", "provider"))
        if date and _iso_unit(origin) and _iso_unit(target) and provider:
            source = text("fx_source", locale, provider=provider)
            add(text("fx_unavailable_fact", locale, date=date, pair=f"{origin}/{target}", source=source))
    elif evidence.source_type == _FX_SOURCE and evidence.id in quote_ids:
        used_date, origin, target, source = (
            data.get(key) for key in ("used_date", "from_currency", "to_currency", "source")
        )
        rate = _decimal(data.get("rate"))
        if used_date and _iso_unit(origin) and _iso_unit(target) and rate is not None and source:
            if source == FX_FIXTURE_SOURCE:
                source = text("fx_source", locale, provider="Frankfurter")
            add(text("fx_reference_fact", locale, date=used_date, unit=f"{target}/{origin}",
                     rate=_number(rate, locale), source=source))
    elif evidence.source_type == _POLICY and isinstance(data.get("text"), str) and data["text"].strip():
        add(data["text"].strip(), _POLICY)
    return claims


def applicable_policy_claims(
    question: str, evidence: Sequence[Evidence], claims: Sequence[Claim], *, locale: str = DEFAULT_LOCALE
) -> list[Claim]:
    """Keep only policy claims whose scoped source addresses the question."""
    applicable = {
        source.id for source in evidence
        if source.source_type == _POLICY and policy_applies(question, _data(source), locale)
    }
    return [
        claim for claim in claims
        if claim.kind == _POLICY and claim.evidence_ids and applicable.issuperset(claim.evidence_ids)
    ]


def refund_qualifier_gaps(
    question: str, evidence: Sequence[Evidence], claims: Sequence[Claim], *, locale: str = DEFAULT_LOCALE
) -> list[str]:
    """Check that the cited refund difference proves its requested day and currency together."""
    if not (matches("refund", question, locale) and matches("refund_fx", question, locale)):
        return []
    has_date, day = requested_day(question, locale)
    scope, original_currencies = refund_currency_scope(question, locale)
    currencies = requested_currencies(scope, locale)
    unknown_currency = has_unrecognized_currency(scope, locale)
    if not (has_date or currencies or unknown_currency or original_currencies):
        return []

    tx_ids = {item.upper() for item in _TX.findall(question)}
    gap_label = f"{text(REFUND_GAP, locale)} ("
    cited = {
        (claim.numeric.calc_evidence_id, claim.text)
        for claim in claims if claim.numeric and claim.text.startswith(gap_label)
    }
    proofs = set()
    for source in evidence:
        data = _data(source)
        if source.source_type == CALCULATION_SOURCE and data.get(_OPERATION) in _REFUND_CALCULATIONS:
            for fact in source_claims(source, locale=locale):
                if (source.id, fact.text) in cited:
                    proofs.add((
                        data["transaction_id"], fact.numeric.unit, data.get("date"), data.get("original_currency"),
                    ))

    gaps = []
    iso_day = day.isoformat() if day else None
    if has_date:
        if iso_day is None:
            gaps.append(text("refund_date_required", locale))
        elif not tx_ids or tx_ids - {tx_id for tx_id, _, paid_on, _ in proofs if paid_on == iso_day}:
            gaps.append(text("refund_date_unproved", locale, date=iso_day))
    if unknown_currency:
        gaps.append(text("refund_requested_currency_unproved", locale))
    scoped_proofs = {
        (tx_id, unit, original) for tx_id, unit, paid_on, original in proofs if not has_date or paid_on == iso_day
    }
    for currency in currencies:
        verified = {tx_id for tx_id, unit, _ in scoped_proofs if unit == currency}
        if not tx_ids or tx_ids - verified:
            gaps.append(text("refund_currency_unproved", locale, currency=currency))
    for currency in original_currencies:
        verified = {tx_id for tx_id, _, unit in scoped_proofs if unit == currency}
        if not tx_ids or tx_ids - verified:
            gaps.append(text("refund_base_currency_unproved", locale, currency=currency))
    return gaps


def qualifier_gaps(
    question: str, evidence: Sequence[Evidence], claims: Sequence[Claim], *, locale: str = DEFAULT_LOCALE
) -> list[str]:
    """Require every explicit date and currency on a status or original charge question."""
    has_status = matches(STATUS_QUESTION, question, locale)
    has_amount = matches(AMOUNT_QUESTION, question, locale)
    has_date, day = requested_day(question, locale)
    currencies = requested_currencies(question, locale) if has_amount else ()
    unknown_currency = has_amount and has_unrecognized_currency(question, locale)
    if not ((has_status or has_amount) and has_date or currencies or unknown_currency):
        return []

    tx_ids = {item.upper() for item in _TX.findall(question)}
    cited = {(ref, claim.text) for claim in claims for ref in claim.evidence_ids}
    gaps = []
    if has_date and has_status:
        if day is None:
            gaps.append(text("status_date_required", locale))
        else:
            verified = {
                source.id.removeprefix(_EVENTS_PREFIX)
                for source in evidence
                if (fact := historical_status(source, day, locale=locale)) and (source.id, fact) in cited
            }
            if not tx_ids or tx_ids - verified:
                gaps.append(text("status_date_unproved", locale, date=day.isoformat()))
    if not has_amount:
        return gaps

    amount_days = set()
    amount_units = set()
    for source in evidence:
        data = _data(source)
        row = data.get("transaction", data)
        original = transaction_facts(source, locale=locale).get(ORIGINAL_AMOUNT_FACT)
        if original and (source.id, original) in cited:
            amount_days.add((row["id"], (row.get("captured_at") or row["created_at"])[:10]))
            amount_units.add((row["id"], row["currency"]))
        if data.get(_OPERATION) == ORIGINAL_CHARGE_AMOUNT and source.source_type == CALCULATION_SOURCE:
            for converted in source_claims(source, locale=locale):
                if (source.id, converted.text) in cited:
                    amount_units.add((data["transaction_id"], converted.numeric.unit))
    if has_date:
        if day is None:
            gaps.append(text("amount_date_required", locale))
        elif not tx_ids or any((tx_id, day.isoformat()) not in amount_days for tx_id in tx_ids):
            gaps.append(text("amount_date_unproved", locale, date=day.isoformat()))
    if unknown_currency:
        gaps.append(text("amount_requested_currency_unproved", locale))
    for currency in currencies:
        if not tx_ids or any((tx_id, currency) not in amount_units for tx_id in tx_ids):
            gaps.append(text("amount_currency_unproved", locale, currency=currency))
    return gaps


def comparison_claim(evidence: Sequence[Evidence], *, start: int = 1, locale: str = DEFAULT_LOCALE) -> Claim | None:
    """Compare two observed transactions using ledger amount, currency and merchant."""
    rows = {}
    for item in evidence:
        if item.source_type not in LEDGER_SOURCE_TYPES:
            continue
        data = _data(item)
        row = data.get("transaction", data)
        if isinstance(row, dict) and all(
            row.get(key) is not None for key in ("id", "merchant_id", "amount_minor", "currency", "customer_id")
        ):
            rows.setdefault(row["id"], (row, item.id))
    if len(rows) != 2:
        return None
    (a, a_ref), (b, b_ref) = (rows[key] for key in sorted(rows))
    if (
        a["merchant_id"] == b["merchant_id"]
        or a["customer_id"] != b["customer_id"]
        or (a["amount_minor"], a["currency"]) != (b["amount_minor"], b["currency"])
    ):
        return None
    ids = f"{a['id']} ({a['merchant_id']}) / {b['id']} ({b['merchant_id']})"
    return Claim(
        id=f"CL{start}",
        kind="inference",
        text=text("comparison_fact", locale, ids=ids),
        evidence_ids=sorted([a_ref, b_ref]),
    )


def answer_for(claims: Iterable[Claim], missing: Iterable[str] = (), *, locale: str = DEFAULT_LOCALE) -> str:
    """Attach citations to claims and name outstanding evidence."""
    lines = [f"{claim.text} [{' '.join(claim.evidence_ids)}]" for claim in claims]
    label = text("missing_information", locale)
    lines.extend(f"{label}: {item}." for item in missing)
    return "\n".join(lines)
