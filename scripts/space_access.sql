-- Apply once as the owner after the Supabase migrations. Enable login separately.
CREATE ROLE ledgerlens_space NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS CONNECTION LIMIT 12;
ALTER ROLE ledgerlens_space SET statement_timeout = '20s';
ALTER ROLE ledgerlens_space SET lock_timeout = '5s';
ALTER ROLE ledgerlens_space SET idle_in_transaction_session_timeout = '45s';
GRANT TEMPORARY ON DATABASE postgres TO ledgerlens_space;
GRANT ledgerlens_classic_query, ledgerlens_recording_reader TO ledgerlens_space;
GRANT USAGE ON SCHEMA ledgerlens_classic, ledgerlens_archive, ledgerlens_chat, public TO ledgerlens_space;
GRANT SELECT ON ledgerlens_archive.legacy_ledgers, ledgerlens_classic.legacy_sources TO ledgerlens_space;
CREATE POLICY space_archive ON ledgerlens_archive.legacy_ledgers FOR SELECT TO ledgerlens_space USING (true);
CREATE POLICY space_sources ON ledgerlens_classic.legacy_sources FOR SELECT TO ledgerlens_space USING (true);

-- New account projections are insert-only. Their source and contents are synthetic.
DO $access$
DECLARE rel regclass;
BEGIN
    FOREACH rel IN ARRAY ARRAY[
        'ledgerlens_classic.generations'::regclass, 'ledgerlens_classic.relations'::regclass,
        'ledgerlens_classic.account_scopes'::regclass
    ] LOOP
        EXECUTE format('GRANT SELECT, INSERT ON %s TO ledgerlens_space', rel);
        EXECUTE format('CREATE POLICY space_read ON %s FOR SELECT TO ledgerlens_space USING (true)', rel);
        EXECUTE format('CREATE POLICY space_insert ON %s FOR INSERT TO ledgerlens_space WITH CHECK (true)', rel);
    END LOOP;
    -- The application enforces session ownership. The browser and Data API have no grants.
    FOREACH rel IN ARRAY ARRAY[
        'public.sandbox_branches'::regclass, 'public.sandbox_commands'::regclass, 'public.sandbox_events'::regclass
    ] LOOP
        EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON %s TO ledgerlens_space', rel);
        EXECUTE format('CREATE POLICY space_backend ON %s TO ledgerlens_space USING (true) WITH CHECK (true)', rel);
    END LOOP;
END
$access$;

GRANT EXECUTE ON FUNCTION ledgerlens_chat.lock_session(text,text) TO ledgerlens_space;
GRANT SELECT, INSERT (scope, session_id) ON ledgerlens_chat.sessions TO ledgerlens_space;
GRANT SELECT, DELETE, INSERT (scope, session_id, kind, message), UPDATE (kind, message)
    ON ledgerlens_chat.messages TO ledgerlens_space;
