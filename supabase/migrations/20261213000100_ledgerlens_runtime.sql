-- Private runtime records. Provision the LangGraph saver separately with setup_checkpoints().
CREATE SCHEMA IF NOT EXISTS ledgerlens_runtime;
REVOKE ALL ON SCHEMA ledgerlens_runtime FROM PUBLIC;

DO $groups$
DECLARE
    runtime_role text;
BEGIN
    FOREACH runtime_role IN ARRAY ARRAY['ledgerlens_supervisor', 'ledgerlens_auditor'] LOOP
        IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = runtime_role) THEN
            BEGIN
                EXECUTE format('CREATE ROLE %I NOLOGIN NOINHERIT', runtime_role);
            EXCEPTION WHEN duplicate_object OR unique_violation THEN
                -- Test databases and independent deployments share cluster role names.
                NULL;
            END;
        END IF;
        IF EXISTS (
            SELECT FROM pg_roles WHERE rolname = runtime_role
              AND (rolcanlogin OR rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls)
        ) THEN
            RAISE EXCEPTION 'Incompatible LedgerLens runtime group: %', runtime_role;
        END IF;
    END LOOP;
END;
$groups$;

CREATE TABLE IF NOT EXISTS ledgerlens_runtime.investigation (
    run text PRIMARY KEY,
    scope text NOT NULL,
    ordering integer NOT NULL,
    question text,
    case_id text,
    strategy text NOT NULL,
    status text NOT NULL,
    fingerprint text NOT NULL,
    projection jsonb,
    UNIQUE (scope, ordering)
);

ALTER TABLE ledgerlens_runtime.investigation ADD COLUMN IF NOT EXISTS request_id text;
CREATE UNIQUE INDEX IF NOT EXISTS investigation_request_scope ON ledgerlens_runtime.investigation (scope, request_id)
    WHERE request_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS ledgerlens_runtime.progress (
    run text NOT NULL REFERENCES ledgerlens_runtime.investigation (run),
    seq integer NOT NULL,
    revision integer NOT NULL,
    notice text NOT NULL,
    origin text NOT NULL,
    PRIMARY KEY (run, seq),
    UNIQUE (run, revision, notice)
);

CREATE TABLE IF NOT EXISTS ledgerlens_runtime.decision (
    id text PRIMARY KEY,
    run text NOT NULL REFERENCES ledgerlens_runtime.investigation (run),
    interrupt text NOT NULL,
    revision integer NOT NULL,
    fingerprint text NOT NULL,
    action text NOT NULL,
    edited_text text,
    receipt jsonb,
    UNIQUE (run, interrupt)
);

CREATE TABLE IF NOT EXISTS ledgerlens_runtime.audit_task (
    id text PRIMARY KEY,
    subject text NOT NULL,
    account text NOT NULL,
    context text NOT NULL,
    message text NOT NULL,
    fingerprint text NOT NULL,
    request jsonb NOT NULL,
    status text NOT NULL,
    opinion jsonb,
    worker text,
    expires timestamptz,
    UNIQUE (subject, account, message)
);

REVOKE ALL ON ALL TABLES IN SCHEMA ledgerlens_runtime FROM PUBLIC;
GRANT USAGE ON SCHEMA ledgerlens_runtime TO ledgerlens_supervisor, ledgerlens_auditor;
GRANT SELECT, INSERT ON ledgerlens_runtime.investigation, ledgerlens_runtime.progress, ledgerlens_runtime.decision
    TO ledgerlens_supervisor;
GRANT UPDATE (status, projection) ON ledgerlens_runtime.investigation TO ledgerlens_supervisor;
GRANT UPDATE (receipt) ON ledgerlens_runtime.decision TO ledgerlens_supervisor;
GRANT SELECT, INSERT ON ledgerlens_runtime.audit_task TO ledgerlens_auditor;
GRANT UPDATE (status, opinion, worker, expires) ON ledgerlens_runtime.audit_task TO ledgerlens_auditor;
