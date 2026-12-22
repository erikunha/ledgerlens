"""The route that serves the evidence graph of a run.

Why the facade reads the domain and the domain never imports the facade: the route reads the run, applies the
scope of the account and assembles the graph with the builder of the domain. The builder knows nothing about
the route, because a domain that imported the facade would be a domain that depends on its caller.

Why the scope of the account is applied when the data is read: the graph of a run is the graph of the account
of the run, and a reader who asks for the run of another account is refused without a word about the run. A
refusal that named the run would confirm the run exists, and the existence of a run of another account is
already a disclosure.

Why the route publishes the count of the nodes it filtered: the graph is scoped, and a reader who cannot see
the scope cannot tell a graph of the whole run from a graph of the account. The count of the filtered nodes is
the scope, in a number.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import psycopg
from fastapi import APIRouter, FastAPI, HTTPException

from ledgerlens.replay.bundle import EVENTS_FILE, BundleError, BundleManifest
from ledgerlens.replay.graph_artifact import ARTIFACT_SCHEMA_VERSION
from ledgerlens.replay.postgres import StoredRecording, validated_recording
from ledgerlens.replay.verdict import published_result_with_claims
from ledgerlens.verify.graph import EvidenceGraph, build_graph

_EVIDENCE_GRAPH_ARTIFACT = "evidence_graph"
_CORPUS_DIGEST_PATTERN = re.compile(r"[0-9a-f]{64}")
_SITE = Path(__file__).resolve().parents[2] / "site"
_CATALOGS = {"replay", "replay-real"}
_NO_RUN = "the run was not found"
_UNAVAILABLE = "the published recording is unavailable"


def _indexed_record(bundle_root: Path, run_id: str) -> dict[str, Any] | None:
    """Look up a published run by its catalog entry without opening local manifests."""
    catalog = bundle_root.name
    if catalog not in _CATALOGS:
        return None
    match = re.fullmatch(rf"{catalog}-(s[0-9]+)", run_id)
    if match is None:
        return None
    folder = match.group(1)
    try:
        records = json.loads((_SITE / catalog / "index.json").read_bytes())
        return next((row for row in records if row["id"] == folder.upper() and row["bundle_path"] == folder), None)
    except (OSError, ValueError, TypeError, KeyError):
        raise HTTPException(status_code=503, detail=_UNAVAILABLE) from None


def _published_corpus_digest(bundle_dir: Path, bundle_digest: str, manifest: BundleManifest) -> str:
    """Read the corpus digest recorded for this bundle. An empty digest means it is unknown."""
    path = bundle_dir.parent / "graph" / f"{bundle_dir.name}.json"
    try:
        artifact = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(artifact, dict):
            return ""
        digest = artifact.get("corpus_digest")
        if not isinstance(digest, str) or not _CORPUS_DIGEST_PATTERN.fullmatch(digest):
            return ""
        if artifact.get("bundle_digest") != bundle_digest:
            return ""
        expected = {
            "artifact": _EVIDENCE_GRAPH_ARTIFACT,
            "schema_version": ARTIFACT_SCHEMA_VERSION,
            "scenario": str(manifest.scenario),
            "run_id": str(manifest.run_id),
            "snapshot_hash": str(manifest.snapshot_sha256 or ""),
        }
    except (OSError, ValueError, KeyError, TypeError):
        return ""
    if any(artifact.get(field) != value for field, value in expected.items()):
        return ""
    return digest


def _account_of(bundle_dir: Path) -> str | None:
    """The account of the run of the bundle, as the artifact of the ledger names it."""
    ledger_path = bundle_dir.parent / "ledger" / f"{bundle_dir.name}.json"
    if not ledger_path.is_file():
        return None
    try:
        ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    accounts = ledger.get("accounts", [])
    return str(accounts[0]["id"]) if accounts else None


def _records_of_the_account(bundle_dir: Path, account: str) -> set[str]:
    """The records of the account, as the rows of the artifact of the ledger name them.

    Why the rows and not the reads: the rows of the account are the records the account holds, and the reads
    are what the run read. A read that names a record the account does not hold is a read out of the scope of
    the account, and the scope is judged against the rows.
    """
    ledger_path = bundle_dir.parent / "ledger" / f"{bundle_dir.name}.json"
    ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
    records: set[str] = set()
    for entry in ledger.get("accounts", []):
        if entry.get("id") != account:
            continue
        for row in entry.get("rows", []):
            records.add(str(row.get("id")))
    return records


def _records_of_each_read(bundle_dir: Path) -> dict[str, set[str]]:
    """The records each read of the ledger named, by the citation of the read, as the artifact names them."""
    ledger_path = bundle_dir.parent / "ledger" / f"{bundle_dir.name}.json"
    ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
    reads: dict[str, set[str]] = {}
    for entry in ledger.get("accounts", []):
        for read in entry.get("reads", []):
            reads[str(read.get("evidence_id"))] = {str(record) for record in read.get("records", [])}
    return reads


def _graph_dict(graph: EvidenceGraph) -> dict[str, Any]:
    """The graph as the route publishes it, with sorted keys so that two reads are byte identical."""
    return {
        "nodes": [
            {
                "id": node.id,
                "kind": node.kind,
                "label": node.label,
                "digest": node.digest,
                "hypothesis": node.hypothesis,
            }
            for node in graph.nodes
        ],
        "edges": [{"source": edge.source, "target": edge.target, "kind": edge.kind} for edge in graph.edges],
        "verdicts": dict(sorted(graph.verdicts.items())),
        "orphans": list(graph.orphans),
        "conflicts": list(graph.conflicts),
        "coverage": {
            "claims": graph.coverage.claims,
            "reached": graph.coverage.reached,
            "share": str(graph.coverage.share),
        },
        "snapshot_hash": graph.snapshot_hash,
    }


def evidence_router(bundle_root: Path) -> APIRouter:
    """Serve the evidence graph for a published recording stored in PostgreSQL.

    The directory holds the derived artifacts that define the account scope.
    Public recordings contain synthetic data and are accessible without a session.
    """
    router = APIRouter()

    @router.get("/evidence/{run_id}")
    def evidence_graph(run_id: str, account: str) -> dict[str, Any]:
        record = _indexed_record(bundle_root, run_id)
        if record is None:
            raise HTTPException(status_code=404, detail=_NO_RUN)
        bundle_dir = bundle_root / record["bundle_path"]
        # The scope of the account is applied when the data is read: a run of another account is refused with
        # a reason that says nothing about the run.
        if _account_of(bundle_dir) != account:
            raise HTTPException(status_code=404, detail=_NO_RUN)

        try:
            source = StoredRecording(record["bundle_digest"])
            manifest, files = validated_recording(source)
            if manifest.run_id != run_id or manifest.scenario != record["id"]:
                raise BundleError("the recording does not match the published catalog entry")
        except (BundleError, psycopg.Error, KeyError, TypeError):
            raise HTTPException(status_code=503, detail=_UNAVAILABLE) from None
        result = published_result_with_claims(files[EVENTS_FILE])
        # The scope of the account: an evidence of the ledger is in the graph when every record it names
        # belongs to the account, and an evidence that names a record of another account is out of the graph.
        # The count of the nodes it filtered is published.
        records = _records_of_the_account(bundle_dir, account)
        reads = _records_of_each_read(bundle_dir)
        in_scope = []
        filtered = 0
        for evidence in result.evidence:
            if evidence.source_type in ("sql", "ledger_api"):
                named = reads.get(evidence.id, set())
                if named and not named <= records:
                    filtered += 1
                    continue
            in_scope.append(evidence)
        result.evidence = in_scope

        graph = build_graph(
            result,
            corpus_digest=_published_corpus_digest(bundle_dir, source.digest, manifest),
            snapshot_hash=manifest.snapshot_sha256 or "",
        )
        body = _graph_dict(graph)
        body["filtered"] = filtered
        return body

    return router


def create_app(bundle_root: Path) -> FastAPI:
    """The application of the evidence graph, over the published bundles of the runs."""
    app = FastAPI(title="LedgerLens evidence graph")
    app.include_router(evidence_router(bundle_root))
    return app
