"""The importer preserves mutation order, command receipts and the original simulator state."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import psycopg
import pytest

from ledgerlens.sandbox.postgres_store import PostgresBranchStore
from ledgerlens.sandbox.store import FileBranchStore, SandboxBranchRow, SandboxCommandRow, SandboxEventRow
from scripts.import_sandbox_branches import import_branches


def branch(branch_id, owner):
    now = datetime(2026, 7, 1, tzinfo=UTC)
    return SandboxBranchRow(branch_id, owner, "case", "snapshot", "base", 0, "base", now, now, now + timedelta(days=1))


def history(store, owner="visitor"):
    row = store.create_branch(branch("branch-with-history", owner))
    for revision, key in enumerate(("z-first", "a-second"), start=1):
        row = replace(row, revision=revision, current_canonical_hash=f"hash-{revision}")
        event = SandboxEventRow(key, row.branch_id, "adjustment", "TX-1", row.created_at.isoformat(), {"n": revision})
        answer = SandboxCommandRow(
            row.branch_id, key, f"digest-{revision}", revision, row.current_canonical_hash,
            [{"amount": str(revision)}], {"approved": True}, [{"holds": True}], row.generation,
        )
        store.commit_events(row.branch_id, owner, [event], row, answer)
    return row


def test_imported_branch_history_survives_restart(tmp_path, database_store):
    source = tmp_path / "sessions"
    store = FileBranchStore(source)
    row = history(store)
    before = {p.relative_to(source): p.read_bytes() for p in source.rglob("*") if p.is_file()}
    assert import_branches(source, database_store.database_url) == (1, 0, 2, 2)
    reopened = PostgresBranchStore(database_store.database_url)
    try:
        assert reopened.get_branch(row.branch_id, row.owner_session) == row
        key = (row.branch_id, row.owner_session)
        assert reopened.read_events(*key) == store.read_events(*key)
        assert reopened.list_commands(*key) == store.list_commands(*key)
        assert import_branches(source, database_store.database_url) == (0, 1, 2, 2)
        assert before == {p.relative_to(source): p.read_bytes() for p in source.rglob("*") if p.is_file()}
    finally:
        reopened.close()


def test_conflict_in_history_rolls_back_the_whole_import(tmp_path, database_store):
    source = tmp_path / "sessions"
    store = FileBranchStore(source)
    row = history(store, "z-owner")
    assert import_branches(source, database_store.database_url).added == 1
    store.create_branch(branch("earlier-branch", "a-owner"))
    next(source.rglob(store.COMMANDS_FILE)).write_text("", encoding="utf-8")
    with pytest.raises(ValueError, match="conflict"):
        import_branches(source, database_store.database_url)
    assert database_store.list_branches("a-owner") == []
    assert len(database_store.list_commands(row.branch_id, "z-owner")) == 2


def test_orphan_branch_history_is_rejected(tmp_path, database_store):
    store = FileBranchStore(tmp_path)
    store.create_branch(branch("lost-row", "owner"))
    metadata = next(tmp_path.rglob(store.BRANCH_FILE))
    metadata.with_name(store.EVENTS_FILE).write_text("", encoding="utf-8")
    metadata.unlink()
    with pytest.raises(ValueError, match="metadata"):
        import_branches(tmp_path, database_store.database_url)
    assert database_store.list_branches("owner") == []


def test_import_refuses_wrong_owner(tmp_path, database_store):
    source = tmp_path / "sessions"
    store = FileBranchStore(source)
    store.create_branch(branch("bad-owner", "original"))
    (source / "original").rename(source / "other")
    with pytest.raises(ValueError, match="owner"):
        import_branches(source, database_store.database_url)
    assert database_store.list_branches("original") == []


EXACT_NUMBER = "0.100000000000000001"
DIFFERENT_NUMBER = "0.100000000000000002"
NUMBER_MARKER = "exact-json-number"


def _replace_first_entry(path, update):
    lines = path.read_text(encoding="utf-8").splitlines()
    entry = json.loads(lines[0])
    update(entry)
    lines[0] = json.dumps(entry).replace(json.dumps(NUMBER_MARKER), EXACT_NUMBER)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _put_exact_number_in_history(store):
    _replace_first_entry(
        next(store.root.rglob(store.EVENTS_FILE)),
        lambda event: event.update(payload={"n": NUMBER_MARKER}),
    )
    _replace_first_entry(
        next(store.root.rglob(store.COMMANDS_FILE)),
        lambda receipt: receipt.update(
            response_diff=[{"n": NUMBER_MARKER}],
            response_verdict={"n": NUMBER_MARKER},
            response_invariants=[{"n": NUMBER_MARKER}],
        ),
    )


def test_import_preserves_exact_json_numbers(tmp_path, database_store):
    source = FileBranchStore(tmp_path / "sessions")
    row = history(source)
    _put_exact_number_in_history(source)

    assert import_branches(source.root, database_store.database_url) == (1, 0, 2, 2)

    with psycopg.connect(database_store.database_url) as connection:
        stored = connection.execute(
            """
            SELECT event.payload->>'n', receipt.response_diff->0->>'n',
                   receipt.response_verdict->>'n', receipt.response_invariants->0->>'n'
            FROM sandbox_events AS event
            JOIN sandbox_commands AS receipt USING (branch_id)
            WHERE event.branch_id = %s AND event.event_uid = %s AND receipt.idempotency_key = %s
            """,
            (row.branch_id, "z-first", "z-first"),
        ).fetchone()
    assert stored == (EXACT_NUMBER,) * 4
    assert import_branches(source.root, database_store.database_url) == (0, 1, 2, 2)


@pytest.mark.parametrize(
    ("side", "changed"),
    [("source", DIFFERENT_NUMBER), ("destination", DIFFERENT_NUMBER), ("destination", "true")],
    ids=["source-number", "destination-number", "destination-boolean"],
)
def test_import_rejects_exact_json_conflicts_and_rolls_back(side, changed, tmp_path, database_store):
    source = FileBranchStore(tmp_path / "sessions")
    row = history(source, "z-owner")
    _put_exact_number_in_history(source)
    assert import_branches(source.root, database_store.database_url).added == 1
    source.create_branch(branch("earlier-branch", "a-owner"))
    if side == "source":
        path = next(source.root.rglob(source.COMMANDS_FILE))
        path.write_text(path.read_text(encoding="utf-8").replace(EXACT_NUMBER, changed, 1), encoding="utf-8")
    else:
        with psycopg.connect(database_store.database_url) as connection:
            connection.execute(
                """
                UPDATE sandbox_commands
                SET response_verdict = jsonb_set(response_verdict, '{n}', %s::jsonb)
                WHERE branch_id = %s AND idempotency_key = %s
                """,
                (changed, row.branch_id, "z-first"),
            )

    with pytest.raises(ValueError, match="conflict"):
        import_branches(source.root, database_store.database_url)

    assert database_store.list_branches("a-owner") == []
    assert len(database_store.list_commands(row.branch_id, row.owner_session)) == 2
    with psycopg.connect(database_store.database_url) as connection:
        verdict = connection.execute(
            "SELECT response_verdict->>'n' FROM sandbox_commands WHERE branch_id = %s AND idempotency_key = %s",
            (row.branch_id, "z-first"),
        ).fetchone()
    assert verdict == (EXACT_NUMBER if side == "source" else changed,)


@pytest.mark.parametrize("explicit_null", [False, True], ids=["missing", "null"])
def test_import_preserves_historical_defaults_with_exact_json(explicit_null, tmp_path, database_store):
    source = FileBranchStore(tmp_path / "sessions")
    row = history(source)

    def remove_fields(entry, *fields):
        for field in fields:
            entry.pop(field)

    def set_legacy_receipt(receipt):
        remove_fields(receipt, "generation", "response_verdict", "response_invariants")
        if explicit_null:
            receipt.update(response_verdict=None, response_invariants=None)
        receipt["response_diff"] = [{"n": NUMBER_MARKER}]

    _replace_first_entry(
        next(source.root.rglob(source.BRANCH_FILE)),
        lambda data: remove_fields(data, "state", "generation"),
    )
    _replace_first_entry(
        next(source.root.rglob(source.EVENTS_FILE)),
        lambda data: remove_fields(data, "origin", "command_id"),
    )
    _replace_first_entry(next(source.root.rglob(source.COMMANDS_FILE)), set_legacy_receipt)

    assert import_branches(source.root, database_store.database_url) == (1, 0, 2, 2)
    assert database_store.get_branch(row.branch_id, row.owner_session) == row
    event = database_store.read_events(row.branch_id, row.owner_session)[0]
    assert (event.origin, event.command_id) == ("sandbox", None)
    with psycopg.connect(database_store.database_url) as connection:
        receipt = connection.execute(
            """
            SELECT response_diff->0->>'n', response_verdict, response_invariants, generation
            FROM sandbox_commands WHERE branch_id = %s AND idempotency_key = %s
            """,
            (row.branch_id, "z-first"),
        ).fetchone()
    assert receipt == (EXACT_NUMBER, {}, [], 0)
    assert import_branches(source.root, database_store.database_url) == (0, 1, 2, 2)
