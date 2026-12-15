"""Store A2A audit tasks with durable deduplication and account-scoped access."""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from time import monotonic, sleep
from typing import Protocol
from uuid import uuid4

from psycopg.types.json import Jsonb
from pydantic import ValidationError

from ledgerlens.multiagent.runtime_db import AUDIT_DATABASE_URL, connect_runtime, runtime_dsn
from ledgerlens.multiagent.state import AuditOpinion, AuditRequest, bound_digest, digest

JSON_PART = "application/json"
AUDIT_SKILL = "audit-payment-evidence"
NOT_FOUND = (-32001, "Task not found")
CONFLICT = (-32099, "Message conflicts with stored content")
INVALID = (-32602, "Invalid parameters")
LEASE_SECONDS = 60
AUDIT_TIMEOUT_SECONDS = 75
POLL_INTERVAL_SECONDS = 0.10
PROTOCOL_VERSION = "0.3.0"
JSONRPC = "2.0"
TRANSPORT = "JSONRPC"
SEND = "message/send"
GET_TASK = "tasks/get"
SUBMITTED = "submitted"
WORKING = "working"
COMPLETED = "completed"
FAILED = "failed"
IN_PROGRESS = frozenset((SUBMITTED, WORKING))
_AUDIT_KEYS = ("case_id", "revision", "proposal_digest", "evidence_version")


class AuditTransport(Protocol):
    def exchange(self, identity: tuple[str, str], request: AuditRequest,
                 handler: Callable[[AuditRequest], AuditOpinion], *, message_id: str) -> AuditOpinion | None: ...


def audit_card(url: str) -> dict:
    return {
        "protocolVersion": PROTOCOL_VERSION,
        "name": "LedgerLens Auditor",
        "url": url,
        "description": "Verify a revision of a payment investigation against scoped evidence.",
        "version": "1.0.0",
        "preferredTransport": TRANSPORT,
        "capabilities": {"streaming": False},
        "defaultInputModes": [JSON_PART],
        "defaultOutputModes": [JSON_PART],
        "securitySchemes": {"session": {"type": "http", "scheme": "bearer"}},
        "security": [{"session": []}],
        "skills": [
            {
                "id": AUDIT_SKILL,
                "name": "Audit evidence",
                "description": "Return a verified audit opinion.",
                "tags": ["audit"],
                "inputModes": [JSON_PART],
                "outputModes": [JSON_PART],
            }
        ],
    }


def send_params(request: AuditRequest, message_id: str) -> dict:
    return {
        "configuration": {"acceptedOutputModes": [JSON_PART], "blocking": False},
        "message": {
            "kind": "message",
            "messageId": message_id,
            "role": "user",
            "parts": [{"kind": "data", "data": request.model_dump(mode="json")}],
        },
    }


def completed_opinion(task: dict, request: AuditRequest) -> AuditOpinion | None:
    try:
        artifacts = task["artifacts"]
        parts = artifacts[0]["parts"]
        if len(artifacts) != 1 or len(parts) != 1 or parts[0]["kind"] != "data":
            return None
        opinion = AuditOpinion.model_validate(parts[0]["data"])
    except (KeyError, IndexError, TypeError, ValidationError):
        return None
    return opinion if all(getattr(request, key) == getattr(opinion, key) for key in _AUDIT_KEYS) else None


def _task(row: Mapping) -> dict:
    task = {"kind": "task", "id": row["id"], "contextId": row["context"], "status": {"state": row["status"]}}
    if row["opinion"] is not None:
        task["artifacts"] = [{"artifactId": row["id"], "parts": [{"kind": "data", "data": row["opinion"]}]}]
    return task


class AuditExchange:
    def __init__(self, dsn: str | None = None):
        self.dsn = runtime_dsn(dsn if dsn is not None else os.getenv(AUDIT_DATABASE_URL))

    def rpc(self, identity: tuple[str, str], body: Mapping) -> dict:
        """Handle the two negotiated JSON-RPC operations after the transport authenticates the caller."""
        if not isinstance(body, Mapping) or type(body.get("id")) not in (int, str):
            return {"jsonrpc": JSONRPC, "id": None, "error": {"code": -32600, "message": "Invalid request"}}
        response = {"jsonrpc": JSONRPC, "id": body["id"]}
        method = body.get("method")
        try:
            if body.get("jsonrpc") != JSONRPC or not isinstance(body.get("params"), dict):
                raise ValueError
            if method == SEND:
                task, error = self._send(identity, body["params"])
            elif method == GET_TASK:
                task_id = body["params"]["id"]
                if not isinstance(task_id, str) or not 0 < len(task_id) <= 128:
                    raise ValueError
                row = self._get(identity, task_id)
                task, error = (_task(row), None) if row else (None, NOT_FOUND)
            else:
                task, error = None, (-32601, "Method not found")
        except (KeyError, ValueError, IndexError, TypeError, ValidationError):
            task, error = None, INVALID
        if error:
            return {**response, "error": {"code": error[0], "message": error[1]}}
        return {**response, "result": task}

    def _send(self, identity: tuple[str, str], params: dict):
        message = params["message"]
        if not isinstance(message, dict) or not isinstance(params.get("configuration", {}), dict):
            return None, INVALID
        parts = message["parts"]
        msg_id = message["messageId"]
        if (
            message.get("kind") != "message"
            or message["role"] != "user"
            or len(parts) != 1
            or parts[0]["kind"] != "data"
            or not isinstance(msg_id, str)
            or not 0 < len(msg_id) <= 128
        ):
            return None, INVALID
        modes = params.get("configuration", {}).get("acceptedOutputModes", [JSON_PART])
        context_id = message.get("contextId")
        if context_id is not None and (not isinstance(context_id, str) or not 0 < len(context_id) <= 128):
            return None, INVALID
        if not isinstance(modes, list) or not all(isinstance(mode, str) for mode in modes):
            return None, INVALID
        if JSON_PART not in modes:
            return None, (-32005, "Content type not supported")
        request = AuditRequest.model_validate(parts[0]["data"])
        canonical = request.model_dump(mode="json")
        fingerprint = digest({"request": canonical, "context": message.get("contextId"), "modes": sorted(modes)})
        with connect_runtime(self.dsn) as db:
            if bound_digest(request, identity[1]) == request.proposal_digest:
                task_id = uuid4().hex
                context_id = context_id or uuid4().hex
                inserted = db.execute(
                    """INSERT INTO audit_task (id,subject,account,context,message,fingerprint,request,status)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
                       ON CONFLICT (subject, account, message) DO NOTHING RETURNING *""",
                    (task_id, *identity, context_id, msg_id, fingerprint, Jsonb(canonical), SUBMITTED),
                ).fetchone()
                if inserted is not None:
                    return _task(inserted), None
            # A fresh statement sees the winning insert after a concurrent conflict is resolved.
            row = db.execute(
                "SELECT * FROM audit_task WHERE subject=%s AND account=%s AND message=%s", (*identity, msg_id)
            ).fetchone()
            if row:
                return (_task(row), None) if row["fingerprint"] == fingerprint else (None, CONFLICT)
            return None, INVALID

    def _get(self, identity: tuple[str, str], task_id: str):
        with connect_runtime(self.dsn) as db:
            return db.execute(
                "SELECT * FROM audit_task WHERE id=%s AND subject=%s AND account=%s", (task_id, *identity)
            ).fetchone()

    def ready(self, identity: tuple[str, str], task_id: str) -> bool:
        with connect_runtime(self.dsn) as db:
            return db.execute(
                """SELECT EXISTS (
                       SELECT 1 FROM audit_task WHERE id=%s AND subject=%s AND account=%s
                       AND (status=%s OR (status=%s AND expires <= clock_timestamp()))
                   ) AS ready""",
                (task_id, *identity, SUBMITTED, WORKING),
            ).fetchone()["ready"]

    def work(self, identity: tuple[str, str], task_id: str, handler: Callable[[AuditRequest], AuditOpinion]) -> bool:
        """Claim a task before running the auditor. A late worker cannot overwrite a newer worker's artifact."""
        token = uuid4().hex
        with connect_runtime(self.dsn) as db:
            claimed = db.execute(
                """UPDATE audit_task SET status=%s, worker=%s, expires=clock_timestamp() + make_interval(secs => %s)
                   WHERE id=%s AND subject=%s AND account=%s
                   AND (status=%s OR (status=%s AND expires <= clock_timestamp())) RETURNING request""",
                (WORKING, token, LEASE_SECONDS, task_id, *identity, SUBMITTED, WORKING),
            ).fetchone()
        if claimed is None:
            return False
        try:
            request = AuditRequest.model_validate(claimed["request"])
            result = AuditOpinion.model_validate(handler(request))
            if any(getattr(request, key) != getattr(result, key) for key in _AUDIT_KEYS):
                raise ValueError("audit revision mismatch")
            status, opinion = COMPLETED, Jsonb(result.model_dump(mode="json"))
        except Exception:
            # The wire status cannot carry private tool errors or turn a failed audit into a vote.
            status, opinion = FAILED, None
        with connect_runtime(self.dsn) as db:
            return bool(
                db.execute(
                    """UPDATE audit_task SET status=%s, opinion=%s, worker=NULL, expires=NULL
                       WHERE id=%s AND subject=%s AND account=%s AND worker=%s
                       AND status=%s AND expires > clock_timestamp()""",
                    (status, opinion, task_id, *identity, token, WORKING),
                ).rowcount
            )

    def exchange(
        self,
        identity: tuple[str, str],
        request: AuditRequest,
        handler: Callable[[AuditRequest], AuditOpinion],
        *,
        message_id: str,
    ) -> AuditOpinion | None:
        sent = self.rpc(identity, {"jsonrpc": JSONRPC, "id": "send", "method": SEND,
                                   "params": send_params(request, message_id)})
        if "error" in sent:
            return None
        task_id = sent["result"]["id"]
        deadline = monotonic() + AUDIT_TIMEOUT_SECONDS
        while monotonic() < deadline:
            if self.ready(identity, task_id):
                self.work(identity, task_id, handler)
            reply = self.rpc(identity, {"jsonrpc": JSONRPC, "id": "get", "method": GET_TASK,
                                        "params": {"id": task_id}})
            task = reply.get("result", {})
            state = task.get("status", {}).get("state")
            if state == COMPLETED:
                return completed_opinion(task, request)
            if state not in IN_PROGRESS:
                return None
            sleep(min(POLL_INTERVAL_SECONDS, max(0, deadline - monotonic())))
        return None
