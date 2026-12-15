"""Index versioned synthetic policies in Supabase and rank their excerpts with pgvector."""

from __future__ import annotations

import math
import os
from collections.abc import Callable, Sequence

from ledgerlens.embeddings import OFFLINE_DIMENSION, OFFLINE_EMBEDDING_ID, OfflineEmbeddings
from ledgerlens.multiagent.locale_data import matches, policy_applies
from ledgerlens.multiagent.profile import LANGUAGE, PolicyChunk, Profile, load_profile
from ledgerlens.multiagent.runtime_db import DATABASE_URL, reader_connection_options

POLICY_DSN_ENV = "SUPABASE_DB_URL"
_MAX_LIMIT = 12
_LOCK_NAMESPACE = 2814031401
_INCOMPATIBLE = "The policy collection is incompatible."
_UNAVAILABLE = "The policy collection is unavailable."

_CREATE_CHUNKS = f"""
    CREATE TABLE IF NOT EXISTS ledgerlens_policy.chunks (
        profile_id text NOT NULL,
        language text NOT NULL,
        embedding_id text NOT NULL,
        chunk_id text COLLATE "C" NOT NULL,
        version text NOT NULL,
        policy_text text NOT NULL,
        embedding extensions.vector({OFFLINE_DIMENSION}) NOT NULL,
        PRIMARY KEY (profile_id, language, embedding_id, chunk_id)
    )
"""

_REINDEX = """
    INSERT INTO ledgerlens_policy.chunks
        (profile_id, language, embedding_id, chunk_id, version, policy_text, embedding)
    VALUES (%s, %s, %s, %s, %s, %s, %s::extensions.vector)
"""

_READ = """
    WITH collection AS (
        SELECT chunk_id, version, policy_text,
               extensions.cosine_distance(embedding, %(vector)s::extensions.vector) AS distance
        FROM ledgerlens_policy.chunks
        WHERE profile_id = %(profile)s AND language = %(language)s AND embedding_id = %(embedding)s
    ), ranked AS (
        SELECT chunk_id, version, policy_text, distance FROM collection
        WHERE CASE WHEN %(eligible)s::text[] IS NULL THEN distance < 1
                   ELSE chunk_id = ANY(%(eligible)s::text[]) END
        ORDER BY distance, chunk_id
        LIMIT %(limit)s
    )
    SELECT ARRAY(SELECT chunk_id FROM collection ORDER BY chunk_id),
           COALESCE(jsonb_agg(jsonb_build_array(chunk_id, version, policy_text) ORDER BY distance, chunk_id), '[]')
    FROM ranked
"""

_READ_CHUNK = """
    SELECT chunk_id, version, policy_text FROM ledgerlens_policy.chunks
    WHERE profile_id = %s AND language = %s AND embedding_id = %s AND chunk_id = %s
"""

PolicySearch = Callable[[str, int], Sequence[str]]


class PolicyBackendError(RuntimeError):
    """The index could not return citations from the approved profile."""


def _vector_text(vector: Sequence[float]) -> str:
    if len(vector) != OFFLINE_DIMENSION or not all(math.isfinite(value) for value in vector):
        raise PolicyBackendError(_INCOMPATIBLE)
    return "[" + ",".join(str(value) for value in vector) + "]"


def _eligible_ids(profile: Profile, query: str) -> list[str] | None:
    if not matches("policy", query, profile.language):
        return None
    return [
        key for key, policy in profile.policies.items() if policy_applies(query, policy.model_dump(), profile.language)
    ]


def profile_policy_search(profile: Profile) -> PolicySearch:
    """Return an explicit fixture search over the approved local policy vectors."""
    def search(query: str, limit: int) -> list[str]:
        vector = OfflineEmbeddings().embed_query(query)
        query_norm = math.hypot(*vector)
        eligible = _eligible_ids(profile, query)
        ranked = []
        keys = profile.policy_vectors if eligible is None else eligible
        for key in keys:
            values = profile.policy_vectors[key]
            norm = query_norm * math.hypot(*values)
            similarity = sum(a * b for a, b in zip(vector, values, strict=True)) / norm if norm else 0.0
            if eligible is not None or similarity > 0:
                ranked.append((-similarity, key))
        return [key for _score, key in sorted(ranked)[:limit]]

    return search


class PgvectorPolicyIndex:
    """Search a versioned database collection and verify citations against the local profile."""

    def __init__(self, dsn: str, profile: Profile, *, require_tls: bool | None = True) -> None:
        if profile.language != LANGUAGE or set(profile.policies) != set(profile.policy_vectors):
            raise PolicyBackendError(_INCOMPATIBLE)
        self._scope = (profile.identity, profile.language, OFFLINE_EMBEDDING_ID)
        self._profile = profile
        self._vectors = {key: _vector_text(vector) for key, vector in profile.policy_vectors.items()}
        self._dsn = dsn
        self._require_tls = require_tls

    @classmethod
    def from_environment(cls, profile: Profile) -> PgvectorPolicyIndex:
        """Use the dedicated reader when configured and the operational DSN otherwise."""
        dsn = os.getenv(POLICY_DSN_ENV) or os.getenv(DATABASE_URL, "")
        return cls(dsn, profile, require_tls=None)

    def _connect(self):
        if not self._dsn:
            raise PolicyBackendError(_UNAVAILABLE)
        try:
            from psycopg import Error, connect
        except ImportError:
            raise PolicyBackendError(_UNAVAILABLE) from None
        try:
            return connect(self._dsn, **reader_connection_options(self._dsn, require_tls=self._require_tls))
        except (Error, ValueError):
            raise PolicyBackendError(_UNAVAILABLE) from None

    def reindex(self) -> int:
        """Atomically load one profile with the maintenance connection."""
        from psycopg import Error

        try:
            with self._connect() as conn:
                conn.execute("SELECT pg_advisory_xact_lock(%s)", (_LOCK_NAMESPACE,))
                conn.execute("CREATE SCHEMA IF NOT EXISTS extensions")
                conn.execute("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA extensions")
                conn.execute("CREATE SCHEMA IF NOT EXISTS ledgerlens_policy")
                conn.execute(_CREATE_CHUNKS)
                conn.execute(
                    "DELETE FROM ledgerlens_policy.chunks "
                    "WHERE profile_id = %s AND language = %s AND embedding_id = %s",
                    self._scope,
                )
                with conn.cursor() as cursor:
                    cursor.executemany(
                        _REINDEX,
                        [(*self._scope, key, policy.version, policy.text, self._vectors[key])
                         for key, policy in self._profile.policies.items()],
                    )
        except Error:
            raise PolicyBackendError(_UNAVAILABLE) from None
        return len(self._profile.policies)

    def search(self, query: str, limit: int) -> list[str]:
        """Return authorized IDs by cosine distance, breaking ties by ID."""
        from psycopg import Error

        if not 1 <= limit <= _MAX_LIMIT:
            raise PolicyBackendError(_INCOMPATIBLE)
        vector = _vector_text(OfflineEmbeddings().embed_query(query))
        profile, language, embedding = self._scope
        parameters = {
            "vector": vector,
            "profile": profile,
            "language": language,
            "embedding": embedding,
            "eligible": _eligible_ids(self._profile, query),
            "limit": limit,
        }
        try:
            with self._connect() as conn:
                keys, selected = conn.execute(_READ, parameters).fetchone()
        except Error:
            raise PolicyBackendError(_UNAVAILABLE) from None
        if keys != sorted(self._profile.policies):
            raise PolicyBackendError(_INCOMPATIBLE)
        return [self._verified_chunk(*row).chunk_id for row in selected]

    def resolve(self, key: str) -> PolicyChunk | None:
        """Read a cited chunk independently by canonical ID and verify its content."""
        from psycopg import Error

        if key not in self._profile.policies:
            return None
        try:
            with self._connect() as conn:
                row = conn.execute(_READ_CHUNK, (*self._scope, key)).fetchone()
        except Error:
            raise PolicyBackendError(_UNAVAILABLE) from None
        if row is None:
            raise PolicyBackendError(_INCOMPATIBLE)
        return self._verified_chunk(*row)

    def _verified_chunk(self, key: str, version: str, passage: str) -> PolicyChunk:
        policy = self._profile.policies.get(key)
        if policy is None or (version, passage) != (policy.version, policy.text):
            raise PolicyBackendError(_INCOMPATIBLE)
        return policy


def main() -> None:
    """Load approved synthetic policies with the maintenance connection."""
    dsn = os.getenv(POLICY_DSN_ENV)
    if not dsn:
        raise SystemExit(f"Configure {POLICY_DSN_ENV}.")
    try:
        count = PgvectorPolicyIndex(dsn, load_profile()).reindex()
    except PolicyBackendError as exc:
        raise SystemExit(str(exc)) from None
    print(f"Indexed {count} policy excerpts.")


if __name__ == "__main__":
    main()
