BEGIN;
SET LOCAL search_path = pg_catalog;

DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'ledgerlens_classic_query') THEN
        CREATE ROLE ledgerlens_classic_query NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT;
    END IF;
END
$$;

GRANT ledgerlens_classic_query TO CURRENT_USER;

CREATE SCHEMA ledgerlens_classic;
REVOKE ALL ON SCHEMA ledgerlens_classic FROM PUBLIC, anon, authenticated, service_role, ledgerlens_classic_query;

CREATE TABLE ledgerlens_classic.generations (
    sha256 text PRIMARY KEY CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    columns_by_table jsonb NOT NULL CHECK (jsonb_typeof(columns_by_table) = 'object')
);
CREATE TABLE ledgerlens_classic.relations (
    generation text NOT NULL REFERENCES ledgerlens_classic.generations,
    relation_name text NOT NULL CHECK (relation_name IN (
        'events', 'projector_state', 'merchants', 'customers', 'transactions',
        'fx_applied', 'refunds', 'chargebacks', 'settlements'
    )),
    rows jsonb NOT NULL CHECK (jsonb_typeof(rows) = 'array'),
    PRIMARY KEY (generation, relation_name)
);
CREATE TABLE ledgerlens_classic.legacy_sources (
    original_sha256 text PRIMARY KEY REFERENCES ledgerlens_archive.legacy_ledgers(sha256),
    generation text NOT NULL REFERENCES ledgerlens_classic.generations
);
CREATE TABLE ledgerlens_classic.account_scopes (
    source text NOT NULL REFERENCES ledgerlens_classic.generations,
    account text NOT NULL CHECK (account ~ '^(C-[0-9]{4}|M-[0-9]{2})$'),
    generation text NOT NULL REFERENCES ledgerlens_classic.generations,
    PRIMARY KEY (source, account)
);
ALTER TABLE ledgerlens_classic.account_scopes ENABLE ROW LEVEL SECURITY;
ALTER TABLE ledgerlens_classic.generations ENABLE ROW LEVEL SECURITY;
ALTER TABLE ledgerlens_classic.relations ENABLE ROW LEVEL SECURITY;
ALTER TABLE ledgerlens_classic.legacy_sources ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON ALL TABLES IN SCHEMA ledgerlens_classic FROM PUBLIC, anon, authenticated, service_role, ledgerlens_classic_query;
COMMIT;
