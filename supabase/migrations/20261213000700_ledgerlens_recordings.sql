BEGIN;
SET LOCAL search_path = pg_catalog;

CREATE SCHEMA ledgerlens_recording;

DO $roles$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'ledgerlens_recording_reader') THEN
        CREATE ROLE ledgerlens_recording_reader NOLOGIN NOINHERIT;
    END IF;
    IF EXISTS (
        SELECT FROM pg_roles
        WHERE rolname = 'ledgerlens_recording_reader'
          AND (rolcanlogin OR rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls)
    ) THEN
        RAISE EXCEPTION 'ledgerlens_recording_reader must be a read-only group.';
    END IF;
END
$roles$;

CREATE TABLE ledgerlens_recording.bundles (
    digest text PRIMARY KEY CHECK (digest = encode(sha256(manifest), 'hex')),
    manifest bytea NOT NULL,
    file_names text[] NOT NULL,
    file_payloads bytea[] NOT NULL,
    CHECK (cardinality(file_names) > 0 AND cardinality(file_names) = cardinality(file_payloads)),
    CHECK (array_position(file_names, NULL) IS NULL AND array_position(file_payloads, NULL) IS NULL)
);

ALTER TABLE ledgerlens_recording.bundles ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON SCHEMA ledgerlens_recording FROM PUBLIC, anon, authenticated, service_role, authenticator;
REVOKE ALL ON TABLE ledgerlens_recording.bundles FROM PUBLIC, anon, authenticated, service_role, authenticator;
GRANT USAGE ON SCHEMA ledgerlens_recording TO ledgerlens_recording_reader;
REVOKE ALL ON TABLE ledgerlens_recording.bundles FROM ledgerlens_recording_reader;
GRANT SELECT ON TABLE ledgerlens_recording.bundles TO ledgerlens_recording_reader;
CREATE POLICY recording_read ON ledgerlens_recording.bundles
    FOR SELECT TO ledgerlens_recording_reader USING (true);

COMMIT;
