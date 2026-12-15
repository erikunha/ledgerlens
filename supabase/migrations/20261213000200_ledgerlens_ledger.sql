BEGIN;
SET LOCAL standard_conforming_strings = on;
SET LOCAL search_path = pg_catalog;

SELECT pg_advisory_xact_lock(2814031402);

CREATE SCHEMA IF NOT EXISTS ledgerlens_ledger;

DO $reader$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'ledgerlens_ledger_reader') THEN
        CREATE ROLE ledgerlens_ledger_reader NOLOGIN NOINHERIT;
    END IF;
    IF EXISTS (
        SELECT FROM pg_roles WHERE rolname = 'ledgerlens_ledger_reader'
          AND (rolcanlogin OR rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls)
    ) THEN
        RAISE EXCEPTION 'ledgerlens_ledger_reader must be a read-only group.';
    END IF;
END;
$reader$;

CREATE TABLE IF NOT EXISTS ledgerlens_ledger.snapshots (
    profile_id text NOT NULL,
    account_id text NOT NULL,
    payload jsonb NOT NULL,
    PRIMARY KEY (profile_id, account_id)
);

ALTER TABLE ledgerlens_ledger.snapshots ENABLE ROW LEVEL SECURITY;

CREATE OR REPLACE FUNCTION ledgerlens_ledger.read_snapshot(requested_profile text, requested_account text)
RETURNS jsonb
LANGUAGE sql
STABLE STRICT SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $read$
    SELECT snapshot.payload
    FROM ledgerlens_ledger.snapshots AS snapshot
    WHERE snapshot.profile_id = requested_profile AND snapshot.account_id = requested_account
$read$;

REVOKE ALL ON SCHEMA ledgerlens_ledger FROM PUBLIC, anon, authenticated, service_role, ledgerlens_ledger_reader;
REVOKE ALL ON TABLE ledgerlens_ledger.snapshots FROM PUBLIC, anon, authenticated, service_role, ledgerlens_ledger_reader;
REVOKE ALL ON FUNCTION ledgerlens_ledger.read_snapshot(text, text)
    FROM PUBLIC, anon, authenticated, service_role, ledgerlens_ledger_reader;
GRANT USAGE ON SCHEMA ledgerlens_ledger TO ledgerlens_ledger_reader;
GRANT EXECUTE ON FUNCTION ledgerlens_ledger.read_snapshot(text, text) TO ledgerlens_ledger_reader;

-- BEGIN PROFILE SEED
DELETE FROM ledgerlens_ledger.snapshots WHERE profile_id = '30d97b7e1846cbbb8eda0f21c5778b89e8ce06cc18e6380a87b93c27feeaa375';

INSERT INTO ledgerlens_ledger.snapshots (profile_id, account_id, payload)
VALUES
    ('30d97b7e1846cbbb8eda0f21c5778b89e8ce06cc18e6380a87b93c27feeaa375', 'C-0205', '{"chargebacks":[],"events":[{"aggregate_id":"TX-2060","aggregate_type":"transaction","event_id":8308,"occurred_at":"2026-10-30T10:15:00Z","type":"payment.authorized"},{"aggregate_id":"TX-2060","aggregate_type":"transaction","event_id":8309,"occurred_at":"2026-10-30T10:15:03Z","type":"payment.captured"},{"aggregate_id":"TX-2061","aggregate_type":"transaction","event_id":8310,"occurred_at":"2026-10-30T10:40:00Z","type":"payment.authorized"},{"aggregate_id":"TX-2061","aggregate_type":"transaction","event_id":8311,"occurred_at":"2026-10-30T10:40:02Z","type":"payment.captured"}],"fx_applied":[],"refunds":[],"settlements":[],"transactions":[{"amount_minor":7500,"captured_at":"2026-10-30T10:40:02Z","card_brand":"mastercard","created_at":"2026-10-30T10:40:00Z","currency":"EUR","customer_id":"C-0205","id":"TX-2061","merchant_id":"M-17","method":"card","status":"captured"},{"amount_minor":7500,"captured_at":"2026-10-30T10:15:03Z","card_brand":"mastercard","created_at":"2026-10-30T10:15:00Z","currency":"EUR","customer_id":"C-0205","id":"TX-2060","merchant_id":"M-03","method":"card","status":"captured"}]}'::jsonb),
    ('30d97b7e1846cbbb8eda0f21c5778b89e8ce06cc18e6380a87b93c27feeaa375', 'C-0412', '{"chargebacks":[],"events":[{"aggregate_id":"TX-2048","aggregate_type":"transaction","event_id":8291,"occurred_at":"2026-10-15T09:12:00Z","type":"payment.authorized"},{"aggregate_id":"TX-2048","aggregate_type":"transaction","event_id":8292,"occurred_at":"2026-10-15T09:12:04Z","type":"payment.captured"},{"aggregate_id":"TX-2048","aggregate_type":"transaction","event_id":8293,"occurred_at":"2026-10-15T09:12:04Z","type":"fx.applied"},{"aggregate_id":"R-0731","aggregate_type":"refund","event_id":8294,"occurred_at":"2026-10-20T14:05:00Z","type":"refund.requested"},{"aggregate_id":"TX-2048","aggregate_type":"transaction","event_id":8295,"occurred_at":"2026-10-20T14:30:00Z","type":"fx.applied"},{"aggregate_id":"R-0731","aggregate_type":"refund","event_id":8296,"occurred_at":"2026-10-20T14:30:00Z","type":"payment.refunded"}],"fx_applied":[{"applied_at":"2026-10-20T14:30:00Z","applied_rate":"5.4931","from_currency":"EUR","id":"FX-9002","kind":"refund","refund_id":"R-0731","to_currency":"BRL","transaction_id":"TX-2048"},{"applied_at":"2026-10-15T09:12:04Z","applied_rate":"5.6679","from_currency":"EUR","id":"FX-9001","kind":"charge","refund_id":null,"to_currency":"BRL","transaction_id":"TX-2048"}],"refunds":[{"created_at":"2026-10-20T14:05:00Z","fx_applied_id":"FX-9002","id":"R-0731","payout_amount_minor":54931,"payout_currency":"BRL","reason":"Customer asked for a full booking refund","requested_amount_minor":10000,"requested_currency":"EUR","resolved_at":"2026-10-20T14:30:00Z","status":"paid","transaction_id":"TX-2048"}],"settlements":[],"transactions":[{"amount_minor":10000,"captured_at":"2026-10-15T09:12:04Z","card_brand":"visa","created_at":"2026-10-15T09:12:00Z","currency":"EUR","customer_id":"C-0412","id":"TX-2048","merchant_id":"M-17","method":"card","status":"refunded"}]}'::jsonb),
    ('30d97b7e1846cbbb8eda0f21c5778b89e8ce06cc18e6380a87b93c27feeaa375', 'M-03', '{"chargebacks":[],"events":[{"aggregate_id":"TX-2060","aggregate_type":"transaction","event_id":8308,"occurred_at":"2026-10-30T10:15:00Z","type":"payment.authorized"},{"aggregate_id":"TX-2060","aggregate_type":"transaction","event_id":8309,"occurred_at":"2026-10-30T10:15:03Z","type":"payment.captured"}],"fx_applied":[],"refunds":[],"settlements":[],"transactions":[{"amount_minor":7500,"captured_at":"2026-10-30T10:15:03Z","card_brand":"mastercard","created_at":"2026-10-30T10:15:00Z","currency":"EUR","customer_id":"C-0205","id":"TX-2060","merchant_id":"M-03","method":"card","status":"captured"}]}'::jsonb),
    ('30d97b7e1846cbbb8eda0f21c5778b89e8ce06cc18e6380a87b93c27feeaa375', 'M-17', '{"chargebacks":[],"events":[{"aggregate_id":"TX-2048","aggregate_type":"transaction","event_id":8291,"occurred_at":"2026-10-15T09:12:00Z","type":"payment.authorized"},{"aggregate_id":"TX-2048","aggregate_type":"transaction","event_id":8292,"occurred_at":"2026-10-15T09:12:04Z","type":"payment.captured"},{"aggregate_id":"TX-2048","aggregate_type":"transaction","event_id":8293,"occurred_at":"2026-10-15T09:12:04Z","type":"fx.applied"},{"aggregate_id":"R-0731","aggregate_type":"refund","event_id":8294,"occurred_at":"2026-10-20T14:05:00Z","type":"refund.requested"},{"aggregate_id":"TX-2048","aggregate_type":"transaction","event_id":8295,"occurred_at":"2026-10-20T14:30:00Z","type":"fx.applied"},{"aggregate_id":"R-0731","aggregate_type":"refund","event_id":8296,"occurred_at":"2026-10-20T14:30:00Z","type":"payment.refunded"},{"aggregate_id":"TX-2061","aggregate_type":"transaction","event_id":8310,"occurred_at":"2026-10-30T10:40:00Z","type":"payment.authorized"},{"aggregate_id":"TX-2061","aggregate_type":"transaction","event_id":8311,"occurred_at":"2026-10-30T10:40:02Z","type":"payment.captured"}],"fx_applied":[{"applied_at":"2026-10-20T14:30:00Z","applied_rate":"5.4931","from_currency":"EUR","id":"FX-9002","kind":"refund","refund_id":"R-0731","to_currency":"BRL","transaction_id":"TX-2048"},{"applied_at":"2026-10-15T09:12:04Z","applied_rate":"5.6679","from_currency":"EUR","id":"FX-9001","kind":"charge","refund_id":null,"to_currency":"BRL","transaction_id":"TX-2048"}],"refunds":[{"created_at":"2026-10-20T14:05:00Z","fx_applied_id":"FX-9002","id":"R-0731","payout_amount_minor":54931,"payout_currency":"BRL","reason":"Customer asked for a full booking refund","requested_amount_minor":10000,"requested_currency":"EUR","resolved_at":"2026-10-20T14:30:00Z","status":"paid","transaction_id":"TX-2048"}],"settlements":[],"transactions":[{"amount_minor":7500,"captured_at":"2026-10-30T10:40:02Z","card_brand":"mastercard","created_at":"2026-10-30T10:40:00Z","currency":"EUR","customer_id":"C-0205","id":"TX-2061","merchant_id":"M-17","method":"card","status":"captured"},{"amount_minor":10000,"captured_at":"2026-10-15T09:12:04Z","card_brand":"visa","created_at":"2026-10-15T09:12:00Z","currency":"EUR","customer_id":"C-0412","id":"TX-2048","merchant_id":"M-17","method":"card","status":"refunded"}]}'::jsonb);
-- END PROFILE SEED

COMMIT;
