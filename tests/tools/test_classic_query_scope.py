"""Check account isolation through the real PostgreSQL query role."""

from contextlib import closing
from decimal import Decimal

import pytest

from ledgerlens.api.accounts import scoped_ledger
from ledgerlens.classic_store import open_projection, publish_document
from ledgerlens.tools.sql import major_amount, open_readonly
from ledgerlens.tools.sql_guard import SqlRejected, guard_sql


def test_classic_query_scope(tmp_path):
    # Seed both accounts before selecting one so a missing payment cannot pass as an isolated payment.
    cols = {
        "transactions": ["id", "customer_id", "merchant_id", "amount_minor"],
        "customers": ["id"],
        "merchants": ["id"],
        "events": ["event_id", "aggregate_id"],
        "refunds": ["id", "transaction_id"],
        "fx_applied": ["id", "transaction_id"],
        "chargebacks": ["id", "transaction_id"],
        "settlements": ["id", "merchant_id"],
        "projector_state": ["name", "last_event_id"],
    }
    items = {t: [] for t in cols}
    items.update(
        transactions=[
            dict(id="TX-0001", customer_id="C-0001", merchant_id="M-01", amount_minor=1005),
            dict(id="TX-0002", customer_id="C-0002", merchant_id="M-01", amount_minor=9000),
        ],
        customers=[dict(id="C-0001"), dict(id="C-0002")],
        merchants=[dict(id="M-01")],
    )
    doc = {
        t: {
            "columns": [[c, "bigint" if c in ("amount_minor", "event_id", "last_event_id") else "text"] for c in names],
            "rows": items[t],
        }
        for t, names in cols.items()
    }
    source = publish_document(doc, tmp_path / "source.ledger.json")
    scoped = scoped_ledger(source, "C-0001", tmp_path / "account.ledger.json")
    with closing(open_readonly(scoped)) as conn:
        assert conn.execute(guard_sql("SELECT id, amount_minor FROM transactions")).fetchall() == [("TX-0001", 1005)]
        assert conn.execute("SHOW transaction_read_only").fetchone() == ("on",)
        assert conn.execute("SELECT has_schema_privilege(current_user, 'ledgerlens_classic', 'USAGE')").fetchone() == (
            False,
        )
    with closing(open_projection(scoped)) as conn:
        assert conn.execute("SELECT id FROM customers").fetchall() == [("C-0001",)]
    with pytest.raises(SqlRejected):
        guard_sql("SELECT * FROM ledgerlens_classic.generations")
    assert major_amount(Decimal("100.5")) == "1.00"
