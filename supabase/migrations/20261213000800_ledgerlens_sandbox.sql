-- Keep the DDL aligned with ledgerlens/sandbox/schema.sql.
BEGIN;

-- The schema of the store of the sandbox: the branches, the events of a branch and the commands of a branch.
--
-- The standalone schema command and the Supabase migration apply the same definitions and access controls.
-- Table, index and column creation is idempotent, so either entry point can upgrade a database in place.
--
-- The three constraints that carry the promises of the specification:
--
--   * the unique key on `(branch_id, event_uid)` is what makes the append idempotent in the database (FR-011);
--   * the unique key on `(branch_id, idempotency_key)` is what makes a repeated request idempotent (FR-012);
--   * the index on the expiry is what the cleanup job reads (FR-024).

-- The branches: the owner session is a column of the row, so the isolation is a condition of the query and not a
-- folder on the disk.
CREATE TABLE IF NOT EXISTS sandbox_branches (
    branch_id              text        PRIMARY KEY,
    owner_session          text        NOT NULL,
    scenario_id            text        NOT NULL,
    base_snapshot_id       text        NOT NULL,
    base_canonical_hash    text        NOT NULL,
    revision               integer     NOT NULL DEFAULT 0,
    current_canonical_hash text        NOT NULL,
    created_at             timestamptz NOT NULL,
    last_activity_at       timestamptz NOT NULL,
    expires_at             timestamptz NOT NULL,
    state                  text        NOT NULL DEFAULT 'active',
    generation             integer     NOT NULL DEFAULT 0
);

-- Every read of a branch filters by the owner session, so this is the index a read of the branches of a visitor
-- uses. The index is created with `IF NOT EXISTS` for the same reason as the tables.
CREATE INDEX IF NOT EXISTS sandbox_branches_owner_session_idx ON sandbox_branches (owner_session);

-- The cleanup job reads the branches whose expiry has passed, whatever their owner (FR-024).
CREATE INDEX IF NOT EXISTS sandbox_branches_expires_at_idx ON sandbox_branches (expires_at);

-- The events of a branch. The key of the table is the branch and the uid of the event, because that pair is what
-- makes an append idempotent (FR-011). The sequence is the order of the append, the same order the file backed
-- store keeps in the lines of its log.
--
-- The type of the event is free text on purpose: the vocabulary of the sandbox is the one of the interpreter, in
-- `ledgerlens/sandbox/projector.py`, and it grows with the code. The marker of an undo is one of its events, and it
-- changes no row, so the table of the events holds the history of the branch in its order (ADR-024).
CREATE TABLE IF NOT EXISTS sandbox_events (
    branch_id    text        NOT NULL REFERENCES sandbox_branches (branch_id) ON DELETE CASCADE,
    event_uid    text        NOT NULL,
    event_type   text        NOT NULL,
    aggregate_id text        NOT NULL,
    occurred_at  text        NOT NULL,
    payload      jsonb       NOT NULL,
    origin       text        NOT NULL DEFAULT 'sandbox',
    command_id   text,
    event_seq    bigint      GENERATED ALWAYS AS IDENTITY,
    appended_at  timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT sandbox_events_pkey PRIMARY KEY (branch_id, event_uid)
);

-- The commands of a branch. The key of the table is the branch and the idempotency key, because that pair is what
-- makes a repeated request idempotent (FR-012). The table is the home of the answer of a command, so a request
-- that arrives twice reads the answer that was already stored instead of doing the work again.
--
-- The whole answer is stored: the diff, the verdict of the case and the invariants of the domain. They are part
-- of the answer of the request, because a later mutation may have moved the case and the replay of a request has
-- to be the answer of that request and not the answer of the state of today.
CREATE TABLE IF NOT EXISTS sandbox_commands (
    branch_id           text        NOT NULL REFERENCES sandbox_branches (branch_id) ON DELETE CASCADE,
    idempotency_key     text        NOT NULL,
    payload_digest      text        NOT NULL,
    revision            integer     NOT NULL,
    canonical_hash      text        NOT NULL,
    response_diff       jsonb       NOT NULL,
    response_verdict    jsonb       NOT NULL DEFAULT '{}'::jsonb,
    response_invariants jsonb       NOT NULL DEFAULT '[]'::jsonb,
    created_at          timestamptz NOT NULL DEFAULT now(),
    generation          integer     NOT NULL DEFAULT 0,
    command_seq         bigint      GENERATED ALWAYS AS IDENTITY,
    CONSTRAINT sandbox_commands_pkey PRIMARY KEY (branch_id, idempotency_key)
);

-- The two columns of the verdict and of the invariants, for a database that already holds the table of an older
-- version of the code. The statement carries `IF NOT EXISTS` for the same reason the tables do, so the script may
-- run over a database that already has the shape.
ALTER TABLE sandbox_commands ADD COLUMN IF NOT EXISTS response_verdict jsonb NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE sandbox_commands ADD COLUMN IF NOT EXISTS response_invariants jsonb NOT NULL DEFAULT '[]'::jsonb;

-- The generation of the branch and the generation of every answer it remembers. The generation counts the resets the
-- branch went through, and it is what marks the answers of the past as stale (ADR-022). The two statements carry
-- `IF NOT EXISTS` for the same reason the others do, so the script may run over a database that already has the shape.
ALTER TABLE sandbox_branches ADD COLUMN IF NOT EXISTS generation integer NOT NULL DEFAULT 0;
ALTER TABLE sandbox_commands ADD COLUMN IF NOT EXISTS generation integer NOT NULL DEFAULT 0;

-- The sequence of the answers of a branch. It is the order of the commit, the same order the file backed store keeps
-- in the lines of its log, so the two stores list the answers of a branch in the same order (ADR-022). The statement
-- carries `IF NOT EXISTS` for the same reason the others do.
ALTER TABLE sandbox_commands ADD COLUMN IF NOT EXISTS command_seq bigint GENERATED ALWAYS AS IDENTITY;

-- The branch store uses its server connection. Hosted API roles must have no privileges even when
-- their default grants are enabled or a role bypasses RLS.
DO $sandbox_access$
DECLARE
    grantees text;
    table_name regclass;
    sequence_name text;
BEGIN
    SELECT concat_ws(', ', 'PUBLIC', string_agg(quote_ident(rolname), ', ' ORDER BY rolname))
      INTO grantees
      FROM pg_roles
     WHERE rolname IN ('anon', 'authenticated', 'service_role', 'authenticator');

    FOREACH table_name IN ARRAY ARRAY[
        'sandbox_branches'::regclass, 'sandbox_events'::regclass, 'sandbox_commands'::regclass
    ] LOOP
        EXECUTE format('ALTER TABLE %s ENABLE ROW LEVEL SECURITY', table_name);
        EXECUTE format('REVOKE ALL PRIVILEGES ON TABLE %s FROM %s', table_name, grantees);
    END LOOP;

    FOREACH sequence_name IN ARRAY ARRAY[
        pg_get_serial_sequence('sandbox_events', 'event_seq'),
        pg_get_serial_sequence('sandbox_commands', 'command_seq')
    ] LOOP
        EXECUTE format('REVOKE ALL PRIVILEGES ON SEQUENCE %s FROM %s', sequence_name, grantees);
    END LOOP;
END
$sandbox_access$;

COMMIT;
