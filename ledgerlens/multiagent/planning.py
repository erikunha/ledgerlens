"""Build offline investigation plans and validate their dependency order."""

import re
from collections.abc import Sequence
from enum import StrEnum
from typing import Any

from ledgerlens.multiagent.facts import AMOUNT_QUESTION, STATUS_QUESTION
from ledgerlens.multiagent.locale_data import DEFAULT_LOCALE, matches, requested_currencies, requested_day, text
from ledgerlens.multiagent.workbench import FX_GAP_BREAKDOWN, ORIGINAL_CHARGE_AMOUNT, PAYMENT_REFUND_DIFFERENCE
from ledgerlens.schemas import Entities, Intent, PlanStep, Triage

MAX_PLAN_STEPS = 12
_TRANSACTION_ID = re.compile(r"\bTX-[0-9]{4}\b", re.IGNORECASE)
_SETTLEMENT_ID = re.compile(r"\bST-[0-9]{4}\b", re.IGNORECASE)
REFUND_INTENT = "refund_discrepancy"
DUPLICATE_INTENT = "duplicate_charge"
STATUS_INTENT = "status_lookup"
UNKNOWN_INTENT = "other"
GROSS_DIFFERENCE_STEP = "S5"


class ReadTool(StrEnum):
    """Names advertised by the workbench and the result schema."""

    LEDGER = "get_ledger_record"
    SQL = "query_ledger"
    POLICY = "search_policies"
    FX = "get_reference_fx"
    CALCULATOR = "calculate"


class PlanError(ValueError):
    """A model proposal failed validation before any tool was called."""


def order_plan(steps: Sequence[PlanStep]) -> list[PlanStep]:
    """Return a stable topological order, refusing ambiguous or oversized plans."""
    if len(steps) > MAX_PLAN_STEPS:
        raise PlanError("PLAN_TOO_LONG")
    known = {step.id for step in steps}
    if len(known) != len(steps):
        raise PlanError("PLAN_DUPLICATE_STEP")
    if any(set(step.depends_on) - known for step in steps):
        raise PlanError("PLAN_UNKNOWN_DEPENDENCY")

    pending = list(steps)
    ordered: list[PlanStep] = []
    finished: set[str] = set()
    while pending:
        ready = next((step for step in pending if finished.issuperset(step.depends_on)), None)
        if ready is None:
            raise PlanError("PLAN_CYCLE")
        ordered.append(ready)
        finished.add(ready.id)
        pending.remove(ready)
    return ordered


def offline_triage(question: str, *, locale: str = DEFAULT_LOCALE) -> Triage:
    """Choose relevant reads from the question, without consulting expected answers."""
    entities = Entities(
        transaction_ids=list(dict.fromkeys(_TRANSACTION_ID.findall(question.upper()))),
        settlement_ids=list(dict.fromkeys(_SETTLEMENT_ID.findall(question.upper()))),
    )
    intent: Intent = UNKNOWN_INTENT
    if entities.transaction_ids and matches("refund", question, locale) and matches("refund_fx", question, locale):
        intent = REFUND_INTENT
        plan = [
            PlanStep(id="S1", goal="Read the transaction, refund and applied rates", tool=ReadTool.LEDGER),
            PlanStep(id="S2", goal="Find the applicable policy", tool=ReadTool.POLICY),
            PlanStep(id="S3", goal="Find the dated FX reference", tool=ReadTool.FX, depends_on=["S1"]),
            PlanStep(id="S4", goal="Break down the refund difference", tool=ReadTool.CALCULATOR, depends_on=["S3"]),
            PlanStep(
                id=GROSS_DIFFERENCE_STEP,
                goal="Calculate only the recorded payment and refund difference if the FX reference is unavailable",
                tool=ReadTool.CALCULATOR,
                depends_on=["S1"],
            ),
        ]
    elif entities.transaction_ids and any(
        matches(feature, question, locale) for feature in ("duplicate", STATUS_QUESTION, AMOUNT_QUESTION)
    ):
        intent = DUPLICATE_INTENT if matches("duplicate", question, locale) else STATUS_INTENT
        plan = [
            PlanStep(id=f"S{index}", goal=f"Read transaction {record_id}", tool=ReadTool.LEDGER)
            for index, record_id in enumerate(entities.transaction_ids, start=1)
        ]
        dated_status = matches(STATUS_QUESTION, question, locale) and requested_day(question, locale)[0]
        if (
            intent == STATUS_INTENT and not dated_status
            and matches(AMOUNT_QUESTION, question, locale) and requested_currencies(question, locale)
        ):
            ledger_steps = len(plan)
            plan += [
                PlanStep(
                    id=f"S{ledger_steps + index}",
                    goal=f"Calculate the original charge for {record_id} at the applied rate",
                    tool=ReadTool.CALCULATOR,
                    depends_on=[f"S{index}"],
                )
                for index, record_id in enumerate(entities.transaction_ids, start=1)
            ]
    elif entities.settlement_ids:
        intent = "settlement_question"
        plan = [PlanStep(id="S1", goal="Read the settlement", tool=ReadTool.LEDGER)]
    elif not entities.transaction_ids and matches("policy", question, locale):
        intent = "policy_question"
        plan = [PlanStep(id="S1", goal="Find the applicable policy", tool=ReadTool.POLICY)]
    else:
        plan = [PlanStep(id="S1", goal="Request a record or payment-policy question")]
    return Triage(
        intent=intent, entities=entities, urgency="normal", plan=plan, needs_clarification=intent == UNKNOWN_INTENT
    )


def offline_arguments(
    step: PlanStep,
    triage: Triage,
    question: str,
    records: dict[str, dict[str, Any]],
    *,
    locale: str = DEFAULT_LOCALE,
) -> dict[str, Any] | None:
    """Use IDs from the request and the FX pair and date from the retrieved ledger."""
    transaction_ids = triage.entities.transaction_ids
    if step.tool == ReadTool.LEDGER:
        if triage.entities.settlement_ids:
            return {"id": triage.entities.settlement_ids[0], "kind": "settlement"}
        record_ids = _TRANSACTION_ID.findall(step.goal)
        dated_status = matches(STATUS_QUESTION, question, locale) and requested_day(question, locale)[0]
        kind = "events" if dated_status else "transaction"
        return {"id": record_ids[0] if record_ids else transaction_ids[0], "kind": kind}
    if step.tool == ReadTool.POLICY:
        if triage.intent == REFUND_INTENT:
            return {"query": text("refund_policy_query", locale), "k": 2}
        return {"query": question}
    if step.tool == ReadTool.FX:
        record = records.get(transaction_ids[0], {})
        refunds = record.get("refunds") or []
        if len(refunds) != 1:
            return None
        refund = refunds[0]
        rate = next((item for item in record.get("fx_applied", []) if item["id"] == refund.get("fx_applied_id")), None)
        if rate is None:
            return None
        return {
            "date": rate["applied_at"][:10],
            "from_currency": rate["from_currency"],
            "to_currency": rate["to_currency"],
        }
    if step.tool == ReadTool.CALCULATOR:
        if triage.intent != REFUND_INTENT:
            (transaction_id,) = _TRANSACTION_ID.findall(step.goal)
            return {"operation": ORIGINAL_CHARGE_AMOUNT, "transaction_id": transaction_id}
        operation = PAYMENT_REFUND_DIFFERENCE if step.id == GROSS_DIFFERENCE_STEP else FX_GAP_BREAKDOWN
        return {"operation": operation, "transaction_id": transaction_ids[0]}
    return None
