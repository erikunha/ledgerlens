BEGIN;
SET LOCAL search_path = pg_catalog;

CREATE SCHEMA IF NOT EXISTS ledgerlens_chat;

CREATE TABLE IF NOT EXISTS ledgerlens_chat.sessions (
    scope text NOT NULL,
    session_id text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (scope, session_id)
);

CREATE TABLE IF NOT EXISTS ledgerlens_chat.messages (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    scope text NOT NULL,
    session_id text NOT NULL,
    kind text NOT NULL CHECK (kind IN ('message', 'summary', 'condensed')),
    message jsonb NOT NULL CHECK (jsonb_typeof(message) = 'object'),
    created_at timestamptz NOT NULL DEFAULT now(),
    legacy_id bigint,
    FOREIGN KEY (scope, session_id) REFERENCES ledgerlens_chat.sessions (scope, session_id),
    UNIQUE (scope, session_id, legacy_id)
);

CREATE INDEX IF NOT EXISTS chat_messages_by_session ON ledgerlens_chat.messages (scope, session_id, id);
CREATE INDEX IF NOT EXISTS chat_context_by_session ON ledgerlens_chat.messages (scope, session_id, id)
    WHERE kind <> 'condensed';

CREATE OR REPLACE FUNCTION ledgerlens_chat.lock_session(p_scope text, p_session_id text)
RETURNS void
LANGUAGE sql
SET search_path = pg_catalog
AS $lock$
    SELECT pg_advisory_xact_lock(hashtextextended(jsonb_build_array('ledgerlens_chat', p_scope, p_session_id)::text, 0));
$lock$;

REVOKE ALL ON SCHEMA ledgerlens_chat FROM PUBLIC, anon, authenticated, service_role;
REVOKE ALL ON ALL TABLES IN SCHEMA ledgerlens_chat FROM PUBLIC, anon, authenticated, service_role;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA ledgerlens_chat FROM PUBLIC, anon, authenticated, service_role;
REVOKE ALL ON FUNCTION ledgerlens_chat.lock_session(text, text) FROM PUBLIC, anon, authenticated, service_role;

GRANT USAGE ON SCHEMA ledgerlens_chat TO ledgerlens_supervisor;
GRANT EXECUTE ON FUNCTION ledgerlens_chat.lock_session(text, text) TO ledgerlens_supervisor;
GRANT SELECT, INSERT (scope, session_id) ON ledgerlens_chat.sessions TO ledgerlens_supervisor;
GRANT SELECT, DELETE, INSERT (scope, session_id, kind, message), UPDATE (kind, message)
    ON ledgerlens_chat.messages TO ledgerlens_supervisor;

COMMIT;
