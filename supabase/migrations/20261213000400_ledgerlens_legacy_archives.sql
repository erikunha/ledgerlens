BEGIN;
SET LOCAL search_path = pg_catalog;

CREATE SCHEMA ledgerlens_archive;

CREATE TABLE ledgerlens_archive.legacy_ledgers (
    sha256 text PRIMARY KEY,
    payload bytea NOT NULL,
    byte_length bigint NOT NULL CHECK (byte_length > 0 AND byte_length = octet_length(payload)),
    table_counts jsonb NOT NULL CHECK (jsonb_typeof(table_counts) = 'object' AND table_counts <> '{}'::jsonb),
    label text CHECK (label ~ '^ledger-[0-9]{1,6}$'),
    archived_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT legacy_ledgers_payload_sha256 CHECK (sha256 = encode(pg_catalog.sha256(payload), 'hex'))
);

ALTER TABLE ledgerlens_archive.legacy_ledgers ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON SCHEMA ledgerlens_archive
    FROM PUBLIC, anon, authenticated, service_role, authenticator,
         ledgerlens_policy_reader, ledgerlens_ledger_reader, ledgerlens_supervisor;
REVOKE ALL ON TABLE ledgerlens_archive.legacy_ledgers
    FROM PUBLIC, anon, authenticated, service_role, authenticator,
         ledgerlens_policy_reader, ledgerlens_ledger_reader, ledgerlens_supervisor;

COMMIT;
