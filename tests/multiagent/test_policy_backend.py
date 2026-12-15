"""Check that both policy indexes return the same versioned citations."""

import json
import os
from dataclasses import replace
from types import MappingProxyType
from unittest.mock import Mock

import psycopg
import pytest

from ledgerlens.multiagent.policy_backend import POLICY_DSN_ENV, PgvectorPolicyIndex, PolicyBackendError
from ledgerlens.multiagent.profile import bundled_resource, load_profile

LOCAL_DB_URL = "LEDGERLENS_TEST_PGVECTOR_DSN"
QUERY = json.loads(bundled_resource("export.json").read_text())["policy_query"]
EXPECTED_POLICY = "policy:cross-currency-refunds#reading-the-difference"


def test_policy_backend_rejects_incompatible_index():
    from ledgerlens.multiagent.policy_backend import PgvectorPolicyIndex, PolicyBackendError
    from ledgerlens.multiagent.profile import load_profile

    profile = load_profile()
    key = next(iter(profile.policies))
    short_vectors = MappingProxyType({**profile.policy_vectors, key: (0.0,)})
    for bad in (replace(profile, language="en"), replace(profile, policy_vectors=short_vectors),
                replace(profile, policy_vectors=MappingProxyType({}))):
        with pytest.raises(PolicyBackendError):
            PgvectorPolicyIndex("postgresql://example.invalid/postgres", bad)


@pytest.mark.parametrize(
    ("address", "pg_hostaddr", "require_tls", "expected", "tls"),
    [
        ("127.0.0.1/postgres?connect_timeout=30", None, None, 30, {}),
        ("[::1]/postgres?connect_timeout=1", None, None, 1, {}),
        ("127.0.0.1/postgres", None, None, 5, {}),
        ("example.invalid/postgres?connect_timeout=30&sslmode=disable", None, None, 5, {"sslmode": "verify-full"}),
        ("localhost,example.invalid/postgres?connect_timeout=30", None, None, 5, {"sslmode": "verify-full"}),
        ("localhost/postgres?connect_timeout=30&hostaddr=192.0.2.1", None, None, 5, {"sslmode": "verify-full"}),
        ("localhost/postgres?connect_timeout=30", "192.0.2.1", None, 5, {"sslmode": "verify-full"}),
        ("localhost/postgres?connect_timeout=30&hostaddr=127.0.0.1", "192.0.2.1", None, 30, {}),
        ("127.0.0.1/postgres?connect_timeout=30", None, True, 30, {"sslmode": "verify-full"}),
        ("localhost/postgres?connect_timeout=30&hostaddr=192.0.2.1", None, False, 5, {}),
    ],
)
def test_policy_connection_timeout(monkeypatch, address, pg_hostaddr, require_tls, expected, tls):
    dsn = f"postgresql://{address}"
    monkeypatch.setenv(POLICY_DSN_ENV, dsn)
    if pg_hostaddr is None:
        monkeypatch.delenv("PGHOSTADDR", raising=False)
    else:
        monkeypatch.setenv("PGHOSTADDR", pg_hostaddr)
    connect = Mock(side_effect=psycopg.OperationalError)
    monkeypatch.setattr(psycopg, "connect", connect)
    profile = load_profile()
    if require_tls is None:
        index = PgvectorPolicyIndex.from_environment(profile)
    else:
        index = PgvectorPolicyIndex(dsn, profile, require_tls=require_tls)

    with pytest.raises(PolicyBackendError):
        index.search(QUERY, 1)

    connect.assert_called_once_with(dsn, connect_timeout=expected, **tls)


@pytest.mark.parametrize("timeout", ["0", "-1", "1.5", "not-an-integer", "", "1_000"])
def test_policy_invalid_timeout_is_sanitized(monkeypatch, timeout):
    monkeypatch.setenv(
        POLICY_DSN_ENV, f"postgresql://reader@127.0.0.1/private_policies?connect_timeout={timeout}"
    )
    monkeypatch.delenv("PGHOSTADDR", raising=False)
    connect = Mock(side_effect=psycopg.OperationalError)
    monkeypatch.setattr(psycopg, "connect", connect)

    with pytest.raises(PolicyBackendError) as error:
        PgvectorPolicyIndex.from_environment(load_profile()).search(QUERY, 1)

    assert str(error.value) == "The policy collection is unavailable."
    assert error.value.__suppress_context__
    connect.assert_not_called()


@pytest.mark.parametrize("dedicated_reader", [True, False])
def test_policy_backend_preserves_citation(monkeypatch, dedicated_reader):
    from ledgerlens.multiagent.ledger_backend import profile_ledger_reader
    from ledgerlens.multiagent.policy_backend import (
        POLICY_DSN_ENV,
        PgvectorPolicyIndex,
        PolicyBackendError,
        profile_policy_search,
    )
    from ledgerlens.multiagent.profile import load_profile
    from ledgerlens.multiagent.runtime_db import DATABASE_URL
    from ledgerlens.multiagent.workbench import SEARCH_POLICIES, open_workbench

    dsn = os.environ.get(LOCAL_DB_URL)
    if not dsn:
        pytest.skip(f"Set {LOCAL_DB_URL} to a disposable loopback PostgreSQL with pgvector.")
    from psycopg.conninfo import conninfo_to_dict

    assert conninfo_to_dict(dsn).get("host") in {"127.0.0.1", "localhost", "::1"}
    profile = load_profile()
    index = PgvectorPolicyIndex(dsn, profile, require_tls=False)
    assert index.reindex() == index.reindex() == len(profile.policies)
    if dedicated_reader:
        monkeypatch.setenv(POLICY_DSN_ENV, dsn)
        monkeypatch.setenv(DATABASE_URL, "postgresql://[invalid")
    else:
        monkeypatch.delenv(POLICY_DSN_ENV, raising=False)
        monkeypatch.setenv(DATABASE_URL, dsn)
    with open_workbench(
        profile, case_id="EC-01", ledger_reader=profile_ledger_reader, policy_search=profile_policy_search(profile)
    ) as local:
        local_hit = local.tools[SEARCH_POLICIES].invoke({"query": QUERY, "k": 1})
        local_ref = local.resolve(EXPECTED_POLICY)
    with open_workbench(profile, case_id="EC-01", ledger_reader=profile_ledger_reader) as hosted:
        hosted_hit = hosted.tools[SEARCH_POLICIES].invoke({"query": QUERY, "k": 1})
        hosted_ref = hosted.resolve(EXPECTED_POLICY)
    assert local_hit["evidence_ids"] == hosted_hit["evidence_ids"] == [EXPECTED_POLICY]
    assert local_hit["data"]["results"][0]["version"] == hosted_hit["data"]["results"][0]["version"] == "2026-10-01"
    assert local_ref.ref == hosted_ref.ref
    wrong_version = PgvectorPolicyIndex(dsn, replace(profile, identity="0" * 64), require_tls=False)
    with pytest.raises(PolicyBackendError):
        wrong_version.search(QUERY, 1)
    monkeypatch.setenv(POLICY_DSN_ENV, "postgresql://[invalid")
    with open_workbench(profile, case_id="EC-01", ledger_reader=profile_ledger_reader) as unavailable:
        result = unavailable.tools[SEARCH_POLICIES].invoke({"query": QUERY, "k": 1})
        assert result["error"]["code"] == "POLICY_UNAVAILABLE"
        assert unavailable.resolve(EXPECTED_POLICY) is None
