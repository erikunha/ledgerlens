"""Define the payment identifiers and table names shared by ledger readers."""

import re
from typing import Literal

TX_ID = r"^TX-[0-9]{4}$"
SETTLEMENT_ID = r"^ST-[0-9]{4}$"
MERCHANT_ID = r"^M-[0-9]{2}$"
_CUSTOMER_ID = r"^C-[0-9]{4}$"
AGGREGATE_ID = rf"^(TX|R|CB|ST)-[0-9]{{4}}$|{MERCHANT_ID}|{_CUSTOMER_ID}"

CUSTOMER_ACCOUNT_ID = re.compile(_CUSTOMER_ID)
MERCHANT_ACCOUNT_ID = re.compile(MERCHANT_ID)

TRANSACTIONS = "transactions"
REFUNDS = "refunds"
CHARGEBACKS = "chargebacks"
FX = "fx_applied"
SETTLEMENTS = "settlements"
EVENTS = "events"
CUSTOMERS = "customers"
MERCHANTS = "merchants"
PROJECTOR_STATE = "projector_state"


def account_kind(account_id: str) -> Literal["customer", "merchant"]:
    """Identify the account type used to scope ledger records."""
    if CUSTOMER_ACCOUNT_ID.match(account_id):
        return "customer"
    if MERCHANT_ACCOUNT_ID.match(account_id):
        return "merchant"
    raise ValueError(f"not an account id: {account_id!r} (use C-nnnn or M-nn)")
