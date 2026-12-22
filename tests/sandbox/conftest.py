"""The fixtures of the sandbox suite: the published files, the base snapshot, the store, the branch layer and the clock.

Why the published files are hashed when this module is imported: the guard of the immutability of the published
artifacts has to see the state before anything was built and before the first fork. A fixture that builds the base
takes its digest too late, and a guard that is scoped to one module never covers the forks of the other modules.

Why the base is built once: the simulation is slow and deterministic, and the base is immutable, so one build per
test session is enough. Every test then reads the same bytes and the same canonical hash, which is what the isolation
and the immutability tests need.

The store lives in a temporary folder of the test, never in the repository: a test must not leave a branch behind.
Every database store starts in an empty schema created for that test. The suite connects through the test DSN
or the local Compose default and removes only the schema it created.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from ledgerlens.run_context import canonical_session_id
from ledgerlens.sandbox.branch import BranchLayer, SandboxBranch
from ledgerlens.sandbox.mutation import MutationCommand
from ledgerlens.sandbox.postgres_store import DEFAULT_DATABASE_URL, PostgresBranchStore, apply_schema
from ledgerlens.sandbox.snapshot import BaseResolver, BaseSnapshot
from ledgerlens.sandbox.store import (
    BranchStore,
    FileBranchStore,
    SandboxEventRow,
    _branch_from_dict,
    _event_to_dict,
)
from ledgerlens.sim.events import canonical_json

from .postgres_tools import TEST_DATABASE_URL_ENV, scratch_schema

SCENARIO_ID = "S01"
OTHER_SCENARIO_ID = "S02"
# The first session has uppercase letters on purpose: the canonical form of the identifier is what names the folder.
SESSION_ID = "Visitor-A"
OTHER_SESSION_ID = "visitor-b"

PROJECT_ROOT = Path(__file__).resolve().parents[2]
# The scenario manifest and the reference to the published generation must survive branch operations.
PUBLISHED_FILES = (PROJECT_ROOT / "data" / "scenarios.json", PROJECT_ROOT / "data" / "ledger.ref.json")

FILE_STORE = "file"
POSTGRES_STORE = "postgres"

# The tests that read the layout of the store on the disk. The layout is a property of the file backed store alone,
# so the database case of them is skipped with an explicit reason.
FILE_LAYOUT_TESTS = frozenset(
    {
        "test_the_folder_of_one_session_holds_no_branch_of_another_session",
        "test_the_two_sessions_have_two_different_folders",
        "test_the_end_of_the_session_purges_the_branches_of_the_session",
    }
)


def _digest(path: Path) -> str | None:
    """The digest of a published file, or None when the file does not exist."""
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


# The digest of the published files, taken when this module is imported: before any fixture and before any base is
# built. Nothing may move them while the suite runs (FR-001, SC-004).
PUBLISHED_DIGESTS_AT_IMPORT = {path.name: _digest(path) for path in PUBLISHED_FILES}


@pytest.fixture(scope="session")
def sandbox_test_dsn() -> str:
    """Connect to the dedicated test server or the local Compose database."""
    psycopg = pytest.importorskip("psycopg", reason="the driver of the sandbox store is unavailable")
    configured = os.environ.get(TEST_DATABASE_URL_ENV, "").strip()
    dsn = configured or DEFAULT_DATABASE_URL
    try:
        with psycopg.connect(dsn, connect_timeout=3):
            pass
    except psycopg.OperationalError:
        if configured:
            pytest.fail(f"could not connect using {TEST_DATABASE_URL_ENV}")
        pytest.skip(f"local PostgreSQL is unavailable; set {TEST_DATABASE_URL_ENV}")
    return dsn


class FakeClock:
    """A clock the test moves by hand, so that the expiry of a branch can be tested without waiting an hour."""

    def __init__(self, now: datetime | None = None) -> None:
        self.now = now or datetime.now(UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, delta: timedelta) -> None:
        self.now += delta


@pytest.fixture(scope="session", autouse=True)
def the_published_files_stay_the_same() -> Iterator[None]:
    """The published files must be byte identical after the whole suite (FR-001, SC-004).

    A file that was absent at the import of this module must be absent at the end too, and a file that was there
    must have the same digest.
    """
    yield
    now = {path.name: _digest(path) for path in PUBLISHED_FILES}
    assert now == PUBLISHED_DIGESTS_AT_IMPORT, "the sandbox wrote to a published artifact"


@pytest.fixture(scope="session")
def published_digests() -> dict[str, str | None]:
    """The digest of the published files, taken when this module was imported."""
    return dict(PUBLISHED_DIGESTS_AT_IMPORT)


@pytest.fixture(scope="session")
def base_resolver(tmp_path_factory: pytest.TempPathFactory) -> BaseResolver:
    """The resolver of the immutable base, with its own working folder outside the repository."""
    return BaseResolver(tmp_path_factory.mktemp("sandbox_base"))


@pytest.fixture(scope="session")
def published_ledger(base_resolver: BaseResolver) -> Path:
    """The published ledger the base is cut from. It is read and never written."""
    base_resolver(SCENARIO_ID)
    return base_resolver.published_ledger_path


@pytest.fixture(scope="session")
def base_snapshot(base_resolver: BaseResolver) -> BaseSnapshot:
    """The base of the scenario S01, built once for the whole test session."""
    return base_resolver(SCENARIO_ID)


@pytest.fixture(params=(FILE_STORE, POSTGRES_STORE))
def store(request: pytest.FixtureRequest, tmp_path: Path) -> BranchStore:
    """The branch store of the contract suite, once for every implementation of the protocol."""
    if request.param == POSTGRES_STORE:
        return request.getfixturevalue("database_store")
    return FileBranchStore(tmp_path / "sandbox")


@pytest.fixture
def file_store(tmp_path: Path) -> BranchStore:
    """The file backed store alone, for the test that compares the two implementations."""
    return FileBranchStore(tmp_path / "sandbox_file")


@pytest.fixture
def database_store(sandbox_test_dsn: str) -> Iterator[PostgresBranchStore]:
    """Apply the production schema to a new schema for this test alone."""
    with scratch_schema(sandbox_test_dsn) as (_, dsn):
        apply_schema(dsn)
        implementation = PostgresBranchStore(dsn)
        try:
            yield implementation
        finally:
            implementation.close()


@pytest.fixture
def clock() -> FakeClock:
    """The clock of the layer and of the facade, moved by hand."""
    return FakeClock()


@pytest.fixture
def layer(store: BranchStore, base_resolver: BaseResolver, clock: FakeClock) -> BranchLayer:
    """The branch layer over the store and the shared base."""
    return BranchLayer(store, base_resolver, clock=clock)


@pytest.fixture
def session_id() -> str:
    return SESSION_ID


@pytest.fixture
def other_session_id() -> str:
    return OTHER_SESSION_ID


@pytest.fixture
def scenario_id() -> str:
    return SCENARIO_ID


@pytest.fixture
def other_scenario_id() -> str:
    return OTHER_SCENARIO_ID


# --- the fixtures of the mutation loop ----------------------------------------------------------------


@pytest.fixture
def owner_session(session_id: str) -> str:
    """The canonical owner of the session: the name the store files the branch under."""
    return canonical_session_id(session_id)


@pytest.fixture
def forked_branch(layer: BranchLayer, session_id: str, scenario_id: str) -> SandboxBranch:
    """The private branch of the scenario, at revision zero, owned by the session of the test."""
    return layer.fork(session_id, scenario_id).branch


@pytest.fixture
def effective_at(clock: FakeClock) -> str:
    """A moment inside the window the server accepts: the day before the clock of the test."""
    return (clock.now - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture
def adjustment_payload(effective_at: str) -> dict[str, object]:
    """The payload of a valid adjustment of the FX rate of the refund of S01."""
    return {"refund_id": "R-0731", "applied_rate": "5.41250000", "effective_at": effective_at}


@pytest.fixture
def adjustment(adjustment_payload: dict[str, object]) -> MutationCommand:
    """The command of the adjustment, with the revision and the key the tests send."""
    return MutationCommand(
        kind="refund.apply_fx_adjustment",
        payload=dict(adjustment_payload),
        reason="the visitor tries another rate",
        expected_revision=0,
        idempotency_key="cmd-0001",
    )


@pytest.fixture
def event_count(store: BranchStore, owner_session: str):
    """A reader of the number of events of a branch, as the store keeps them."""

    def count(branch_id: str) -> int:
        return len(store.read_events(branch_id, owner_session))

    return count


@pytest.fixture
def tamper_events(store: BranchStore):
    """A writer that replaces the events of a branch, the way a crash or a corruption would.

    Why the fixture is here: the test that proves the refusal of a branch that cannot prove its own state has to
    build that state honestly, and the two stores keep their events in two different places. The branch is found
    by its identifier, so the writer works on a branch of any session. The store of the test lives in a temporary
    folder or in the database of the suite, never in the published artifacts.
    """

    def replace(branch_id: str, events: list[SandboxEventRow]) -> None:
        if isinstance(store, FileBranchStore):
            for path in sorted(store.root.glob(f"*/*/{store.BRANCH_FILE}")):
                row = _branch_from_dict(json.loads(path.read_text(encoding="utf-8")))
                if row.branch_id == branch_id:
                    (path.parent / store.EVENTS_FILE).write_text(
                        "".join(canonical_json(_event_to_dict(row)) + "\n" for row in events), encoding="utf-8"
                    )
                    return
            raise AssertionError(f"the branch {branch_id} is not in the store of the test")
        store._run("DELETE FROM sandbox_events WHERE branch_id = %s", (branch_id,))
        for event in events:
            store._run(
                "INSERT INTO sandbox_events (branch_id, event_uid, event_type, aggregate_id, occurred_at, payload,"
                " origin, command_id) VALUES (%s,%s,%s,%s,%s,%s::jsonb,%s,%s)",
                (
                    event.branch_id,
                    event.event_uid,
                    event.event_type,
                    event.aggregate_id,
                    event.occurred_at,
                    canonical_json(event.payload),
                    event.origin,
                    event.command_id,
                ),
            )

    return replace


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Skips the tests that read the layout of the store on the disk when the store is not the file backed one.

    Why: the layout on the disk is a property of the file backed store, and a test that reads it says nothing about
    the database one. The reason of the skip is explicit, so the report of the suite shows what did not run.
    """
    for item in items:
        name, _, parameter = item.name.partition("[")
        if name not in FILE_LAYOUT_TESTS or not parameter:
            continue
        implementation = parameter.rstrip("]")
        if implementation == "file":
            continue
        item.add_marker(
            pytest.mark.skip(
                reason=f"the layout on the disk belongs to the file backed store, not to the {implementation} one"
            )
        )
