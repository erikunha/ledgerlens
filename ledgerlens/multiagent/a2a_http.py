"""Connect the supervisor and auditor with a scoped A2A transport."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from time import monotonic, sleep
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
import psycopg
from starlette.applications import Starlette
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from ledgerlens.multiagent.a2a import (
    AUDIT_SKILL,
    AUDIT_TIMEOUT_SECONDS,
    COMPLETED,
    GET_TASK,
    IN_PROGRESS,
    JSON_PART,
    JSONRPC,
    POLL_INTERVAL_SECONDS,
    PROTOCOL_VERSION,
    SEND,
    TRANSPORT,
    AuditExchange,
    audit_card,
    completed_opinion,
    send_params,
)
from ledgerlens.multiagent.auditor import audit_graph
from ledgerlens.multiagent.profile import load_profile
from ledgerlens.multiagent.runtime_db import AUDIT_DATABASE_URL as AUDIT_DSN_ENV
from ledgerlens.multiagent.server_auth import require_projected_tracing, resolve_bearer
from ledgerlens.multiagent.state import AuditOpinion, AuditRequest
from ledgerlens.multiagent.workbench import open_workbench

ORIGIN_ENV = "LEDGERLENS_A2A_ORIGIN"
SERVER_TOKENS_ENV = "LEDGERLENS_A2A_SERVER_TOKENS"
CLIENT_TOKENS_ENV = "LEDGERLENS_A2A_CLIENT_TOKENS"
CARD_PATH = "/.well-known/agent-card.json"
RPC_PATH = "/a2a"
MAX_BODY_BYTES = 256 * 1024
REQUEST_TIMEOUT_SECONDS = 4.0
_LOOPBACK = frozenset(("127.0.0.1", "::1"))
_HTTPS = "https"
_HTTP = "http"
_RUN_CREATION = re.compile(r"/threads/[^/]+/runs(?:/(?:wait|stream))?")
_REJECT = "reject"


def approved_origin(raw: str) -> str:
    """Use HTTPS except for explicit numeric loopback addresses."""
    value = urlsplit(raw)
    if (
        not value.hostname or value.username is not None or value.password is not None
        or value.path not in ("", "/") or "?" in raw or "#" in raw
        or any(char.isspace() or ord(char) < 32 or char == "\\" for char in raw)
        or (value.scheme != _HTTPS and (value.scheme != _HTTP or value.hostname not in _LOOPBACK))
    ):
        raise ValueError("Invalid A2A origin.")
    host = f"[{value.hostname}]" if ":" in value.hostname else value.hostname
    port = value.port
    return f"{value.scheme}://{host}" + (f":{port}" if port is not None else "")


def client_bearer(subject: str) -> str | None:
    try:
        configured = json.loads(os.getenv(CLIENT_TOKENS_ENV, ""))
        token = configured.get(subject)
    except (ValueError, AttributeError):
        return None
    return token if isinstance(token, str) and token.isascii() and not any(c.isspace() for c in token) else None


def _supports_json(modes: object) -> bool:
    return isinstance(modes, list) and JSON_PART in modes


def _reject_json_constant(_value: str):
    raise ValueError("Invalid JSON number.")


def _read_request(data: bytes | bytearray):
    return json.loads(data, parse_constant=_reject_json_constant)


async def _bounded_body(request: Request) -> bytearray | None:
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > MAX_BODY_BYTES:
            return None
        data.extend(chunk)
    return data


def _verified_profile_opinion(account: str, request: AuditRequest) -> AuditOpinion:
    profile = load_profile()
    with open_workbench(profile, case_id=request.case_id, account_id=account) as workbench:
        if request.evidence_version != workbench.evidence_version:
            raise ValueError("Evidence version unavailable.")
        graph = audit_graph(workbench.resolve, locale=profile.language)
        result = graph.invoke({"request": request.model_dump(mode="json")})
        return AuditOpinion.model_validate(result["opinion"])


async def _card(_request: Request) -> Response:
    try:
        origin = approved_origin(os.getenv(ORIGIN_ENV, ""))
    except ValueError:
        return Response(status_code=503)
    return JSONResponse(audit_card(origin + RPC_PATH))


async def _rpc(request: Request) -> Response:
    identity = resolve_bearer(request.headers.get("authorization"), os.getenv(SERVER_TOKENS_ENV, ""))
    if identity is None:
        return Response(status_code=401, headers={"WWW-Authenticate": "Bearer"})
    try:
        require_projected_tracing()
        approved_origin(os.getenv(ORIGIN_ENV, ""))
    except (RuntimeError, ValueError):
        return Response(status_code=503)
    if request.headers.get("content-type", "").split(";", 1)[0].lower() != JSON_PART:
        return Response(status_code=415)
    data = await _bounded_body(request)
    if data is None:
        return Response(status_code=413)
    try:
        body = _read_request(data)
    except (ValueError, RecursionError):
        return JSONResponse({"jsonrpc": JSONRPC, "id": None, "error": {"code": -32700, "message": "Parse error"}})

    def admit() -> JSONResponse:
        exchange = AuditExchange(os.getenv(AUDIT_DSN_ENV))
        reply = exchange.rpc(identity, body)
        task = reply.get("result")
        background = None
        if task and exchange.ready(identity, task["id"]):
            background = BackgroundTask(
                exchange.work, identity, task["id"], lambda item: _verified_profile_opinion(identity[1], item)
            )
        return JSONResponse(reply, background=background)

    try:
        return await run_in_threadpool(admit)
    except (psycopg.Error, ValueError):
        return Response(status_code=503)


class RejectConcurrentRuns:
    """Force the provider to atomically reject another run on an occupied thread."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (scope["type"] != "http" or scope["method"] != "POST"
                or not _RUN_CREATION.fullmatch(scope["path"].removeprefix(scope.get("root_path", "")))):
            await self.app(scope, receive, send)
            return
        data = await _bounded_body(Request(scope, receive))
        if data is None:
            await Response(status_code=413)(scope, receive, send)
            return
        try:
            payload = _read_request(data)
            if not isinstance(payload, dict):
                raise ValueError("Expected a JSON object.")
            payload["multitask_strategy"] = _REJECT
            data = json.dumps(payload, separators=(",", ":")).encode()
        except (ValueError, RecursionError):
            await Response(status_code=400)(scope, receive, send)
            return
        headers = [(key, value) for key, value in scope["headers"] if key.lower() != b"content-length"]
        headers.append((b"content-length", str(len(data)).encode()))
        replayed = False

        async def rewritten_body():
            nonlocal replayed
            if replayed:
                return await receive()
            replayed = True
            return {"type": "http.request", "body": data, "more_body": False}

        await self.app({**scope, "headers": headers}, rewritten_body, send)


app = Starlette(routes=[Route(CARD_PATH, _card), Route(RPC_PATH, _rpc, methods=["POST"])])
app.add_middleware(RejectConcurrentRuns)


class HttpAuditExchange:
    """Discover an auditor, submit a dossier and poll the same task until the deadline."""

    def __init__(self, origin: str, bearer: str, client: httpx.Client):
        self.origin = approved_origin(origin)
        self.bearer = bearer
        self.client = client

    def _json(self, method: str, path: str, deadline: float, **kwargs) -> dict:
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise ValueError("A2A deadline exceeded.")
        request = self.client.build_request(method, self.origin + path,
                                            timeout=min(remaining, REQUEST_TIMEOUT_SECONDS), **kwargs)
        if path == CARD_PATH:
            request.headers.pop("authorization", None)
            request.headers.pop("cookie", None)
        response = self.client.send(request, stream=True, auth=None, follow_redirects=False)
        try:
            response.raise_for_status()
            data = bytearray()
            for chunk in response.iter_bytes():
                if len(data) + len(chunk) > MAX_BODY_BYTES or monotonic() >= deadline:
                    raise ValueError("A2A response limit exceeded.")
                data.extend(chunk)
        finally:
            response.close()
        result = _read_request(data)
        if not isinstance(result, dict):
            raise ValueError("Invalid A2A response.")
        return result

    def _discover(self, deadline: float) -> None:
        card = self._json("GET", CARD_PATH, deadline)
        if (
            card["url"] != self.origin + RPC_PATH or card["protocolVersion"] != PROTOCOL_VERSION
            or card["preferredTransport"] != TRANSPORT
            or not _supports_json(card["defaultInputModes"]) or not _supports_json(card["defaultOutputModes"])
            or not any(
                skill["id"] == AUDIT_SKILL
                and _supports_json(skill["inputModes"])
                and _supports_json(skill["outputModes"])
                for skill in card["skills"]
            )
        ):
            raise ValueError("Incompatible A2A card.")

    def _call(self, method: str, params: dict, deadline: float) -> dict:
        call_id = uuid4().hex
        body = {"jsonrpc": JSONRPC, "id": call_id, "method": method, "params": params}
        while monotonic() < deadline:
            try:
                reply = self._json("POST", RPC_PATH, deadline, json=body,
                                   headers={"Authorization": f"Bearer {self.bearer}"})
            except httpx.TransportError:
                sleep(min(POLL_INTERVAL_SECONDS, max(0, deadline - monotonic())))
                continue
            if ("error" in reply or reply.get("id") != call_id or reply.get("jsonrpc") != JSONRPC
                    or not isinstance(reply.get("result"), dict)):
                raise ValueError("Incompatible A2A response.")
            task = reply["result"]
            if task.get("kind") != "task" or not all(
                isinstance(task.get(key), str) and 0 < len(task[key]) <= 128 for key in ("id", "contextId")
            ):
                raise ValueError("Invalid A2A task.")
            return task
        raise ValueError("A2A deadline exceeded.")

    def exchange(self, identity: tuple[str, str], request: AuditRequest,
                 handler: Callable[[AuditRequest], AuditOpinion] | None, *, message_id: str) -> AuditOpinion | None:
        deadline = monotonic() + AUDIT_TIMEOUT_SECONDS
        try:
            self._discover(deadline)
            sent = self._call(SEND, send_params(request, message_id), deadline)
            task = sent
            while monotonic() < deadline:
                status = task["status"]["state"]
                if status == COMPLETED:
                    return completed_opinion(task, request)
                if status not in IN_PROGRESS:
                    return None
                sleep(min(POLL_INTERVAL_SECONDS, max(0, deadline - monotonic())))
                task = self._call(GET_TASK, {"id": sent["id"]}, deadline)
                if task["id"] != sent["id"] or task["contextId"] != sent["contextId"]:
                    return None
        except (httpx.HTTPError, KeyError, TypeError, ValueError, RecursionError):
            return None
        return None
