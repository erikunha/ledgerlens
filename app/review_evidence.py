"""Derive displayable refund facts from the verified references and scoped profile ledger."""

from collections.abc import Iterable
from datetime import UTC, datetime
from decimal import Decimal

from app.language import EN, PT
from ledgerlens.ledger import FX, REFUNDS, TRANSACTIONS
from ledgerlens.multiagent.ledger_backend import profile_ledger_reader
from ledgerlens.multiagent.profile import Profile
from ledgerlens.multiagent.workbench import APPLIED_CHARGE, FX_GAP_BREAKDOWN, PAYMENT_REFUND_DIFFERENCE
from ledgerlens.tools.calculator import compute
from ledgerlens.tools.sql import major_amount

_CURRENCY_SYMBOLS = {"BRL": "R$", "EUR": "€", "USD": "US$"}
_REFUND_PAIR = ("EUR", "BRL")
_PAID = "paid"
_REFUND = "refund"


def _money(value: str, currency: str, language: str) -> str:
    if language == EN:
        return f"{currency} {Decimal(value):,.2f}"
    amount = f"{Decimal(value):,.2f}".translate(str.maketrans(",.", ".,"))
    return f"{_CURRENCY_SYMBOLS.get(currency, currency)} {amount}"


def _date(value: str) -> datetime:
    return datetime.fromisoformat(value).astimezone(UTC)


def review_facts(profile: Profile, case_id: str, evidence_ids: Iterable[str], *, language: str = PT) -> dict | None:
    """Show facts only when the review cites the relevant ledger and calculation."""
    case = profile.cases.get(case_id)
    if case is None:
        return None
    ledger = profile_ledger_reader(profile, case.account_id)
    refs = set(evidence_ids)
    for tx in ledger.rows(TRANSACTIONS):
        tx_id = tx["id"]
        if f"api:transaction:{tx_id}" not in refs:
            continue
        has_breakdown = f"calc:{FX_GAP_BREAKDOWN}:{tx_id}" in refs
        has_difference = f"calc:{PAYMENT_REFUND_DIFFERENCE}:{tx_id}" in refs
        if not (has_breakdown or has_difference):
            continue
        refunds = [row for row in ledger.rows(REFUNDS, tx_id) if row["status"] == _PAID]
        fx = ledger.rows(FX, tx_id)
        charges = [row for row in fx if row["kind"] == APPLIED_CHARGE]
        if len(refunds) != 1 or len(charges) != 1:
            continue
        refund, charge = refunds[0], charges[0]
        applied = next((row for row in fx if row["id"] == refund["fx_applied_id"]), None)
        if applied is None or applied["kind"] != _REFUND or applied["refund_id"] != refund["id"]:
            continue
        original, currency = tx["currency"], refund["payout_currency"]
        # The summary describes a full euro refund paid in reais.
        if (original, currency) != _REFUND_PAIR or refund["requested_amount_minor"] != tx["amount_minor"]:
            continue
        if (charge["from_currency"], charge["to_currency"], refund["requested_currency"]) != (
            original,
            currency,
            original,
        ) or (applied["from_currency"], applied["to_currency"]) != (original, currency):
            continue
        amount = major_amount(tx["amount_minor"])
        payout = major_amount(refund["payout_amount_minor"])
        if amount is None or payout is None or not tx["captured_at"] or not refund["resolved_at"]:
            continue
        paid_day = _date(tx["captured_at"])
        refund_day = _date(refund["resolved_at"])
        key = f"{original}:{currency}:{_date(applied['applied_at']).date().isoformat()}"
        quote = profile.quotes.get(key)
        quote_verified = quote is not None and key != case.missing_fx and f"fx:{key}" in refs
        if not has_difference and not (has_breakdown and quote_verified):
            continue
        paid, _ = compute("convert", {"amount": amount, "rate": charge["applied_rate"]})
        gap, _ = compute("difference", {"a": paid, "b": payout})
        if Decimal(gap) <= 0:
            continue
        unit = f"{currency}/{original}"
        date_format = "%Y-%m-%d" if language == EN else "%d/%m/%Y"
        separator = "." if language == EN else ","
        facts = {
            "kind": _REFUND,
            "transaction_id": tx_id,
            "currency": original,
            "amount": _money(amount, original, language),
            "paid_on": paid_day.strftime(date_format),
            "paid_rate": f"{charge['applied_rate'].replace('.', separator)} {unit}",
            "paid": _money(paid, currency, language),
            "refunded_on": refund_day.strftime(date_format),
            "refunded_rate": f"{applied['applied_rate'].replace('.', separator)} {unit}",
            "refunded": _money(payout, currency, language),
            "gap": _money(gap, currency, language),
            "missing_rate": not quote_verified,
        }
        if has_breakdown and quote_verified:
            parts, _ = compute(
                FX_GAP_BREAKDOWN,
                {
                    "units": amount,
                    "charge_rate": charge["applied_rate"],
                    "refund_reference_rate": quote.rate,
                    "refund_applied_rate": applied["applied_rate"],
                },
            )
            if parts["refund"] != payout:
                return facts if has_difference else None
            facts.update(
                reference_rate=f"{quote.rate.replace('.', separator)} {unit}",
                rate_move=_money(parts["rate_move"], currency, language),
                markup=_money(parts["markup"], currency, language),
                markup_pct=f"{parts['markup_pct'].replace('.', separator)}%",
            )
        return facts
    return None
