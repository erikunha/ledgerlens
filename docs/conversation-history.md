# Conversation history

Set `LEDGERLENS_DATABASE_URL` in the process environment and apply the [Supabase migrations](../supabase/migrations). The AgentExecutor integration uses the private `ledgerlens_chat` schema, including in offline mode. The classic Streamlit investigation keeps its conversation in session memory. The multiagent supervisor saves its checkpoints in `ledgerlens_runtime`. A legacy SQLite ledger contains payment records.

New installations can omit `db_path` and `history_db_path`. The application uses the stable `default` scope in the configured database. With an explicit path, `history_scope` resolves the path and hashes it into a scope identifier. A conversation is identified by its scope and `session_id`.

## Restore a legacy chat snapshot

Obtain a consistent copy of the legacy SQLite chat database using the SQLite backup tool or by stopping the legacy writer before copying. The source must contain the chat tables `sessions` and `messages`. Keep the copy protected since it contains conversation text.

Apply the migrations and run the CLI from the product checkout. Set `LEDGERLENS_DATABASE_URL` to a private connection with permission to insert legacy IDs and timestamps, such as the schema owner. The normal application role has narrower insert permissions.

Use the default target scope if the old caller omitted the history path.

```sh
.venv/bin/python -m scripts.import_chat_history /path/to/chat-copy.sqlite --default-scope
```

If the old caller supplied a history path, pass its original resolved absolute path as the selector. The database copy can live at a different path. Continue to use the same original selector when reopening these conversations.

```sh
.venv/bin/python -m scripts.import_chat_history /path/to/chat-copy.sqlite --legacy-path /original/path/history.db
```

The importer reads the source in a single read-only SQLite transaction. It preserves session and message timestamps, legacy IDs, order within each session, roles, text, summary and condensation status, and any tool call metadata still present. A legacy condensed row may have lost its tool metadata when the old store replaced it with a condensation marker.

The PostgreSQL transaction verifies every session against the source before committing. Rerunning the same import against an unchanged target verifies the same rows without duplicating them. If any matching target session already holds different rows or timestamps, the CLI aborts the entire import. Import before reopening those sessions in the application. Success prints counts of verified sessions and messages.
