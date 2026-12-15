"""Bind Agent Server requests and resources to operator-configured credentials."""

import hashlib
import hmac
import json
import os
import re
from enum import StrEnum
from functools import lru_cache
from typing import Any, Literal

from langgraph_sdk import Auth
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ledgerlens.config import LANGSMITH_TRACING_ENV
from ledgerlens.multiagent.state import READER, REVIEWER

TOKENS_ENV = "LEDGERLENS_DEPLOYMENT_TOKENS"
MODE_ENV = "LEDGERLENS_DEPLOYMENT_MODE"
OWNER_KEY = "owner"
_AUTOTRACE_V2_ENV = "LANGSMITH_TRACING_V2"
_AUTOTRACE_V2_LEGACY_ENV = "LANGCHAIN_TRACING_V2"
_DISABLED = "false"
_ENABLED = "true"
_TOKEN_DIGEST = "token_sha256"
_ACCOUNT_ID = "account_id"
_ROLE = "role"
_BEARER = "bearer"
_BAD_AUTH = "Invalid credential."
_FORBIDDEN = "Operation unavailable."
_TOKEN_PATTERN = re.compile(r"[A-Za-z0-9._~+/-]{32,256}={0,2}")
_DIGEST_PATTERN = re.compile(r"[a-f0-9]{64}")
_IDENTITY_PATTERN = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}")
_ACCOUNT_PATTERN = re.compile(r"[CM]-[0-9]{2,4}")

auth = Auth()


class DeploymentMode(StrEnum):
    HOSTED = "hosted"
    LOCAL = "local"


class ReviewDecision(BaseModel):
    """Bind the human decision to the revision and interrupt shown to the owner."""

    model_config = ConfigDict(extra="forbid", strict=True)
    interrupt_id: str = Field(min_length=1, max_length=128)
    revision: int = Field(ge=1)
    decision: Literal["approve", "edit", "reject"]
    text: str | None = Field(default=None, max_length=8000)


def require_projected_tracing() -> None:
    """Check trace configuration before admitting data to the graph."""
    if os.getenv(LANGSMITH_TRACING_ENV, "").casefold() != _DISABLED:
        raise RuntimeError(f"Set {LANGSMITH_TRACING_ENV}={_DISABLED} before accepting graph input.")
    # The SDK checks the V2 flags before its standard tracing flag.
    canonical_v2 = os.getenv(_AUTOTRACE_V2_ENV, "")
    effective_v2 = canonical_v2 if canonical_v2.strip() else os.getenv(_AUTOTRACE_V2_LEGACY_ENV)
    if effective_v2 == _ENABLED:
        raise RuntimeError(f"Set {_AUTOTRACE_V2_ENV}={_DISABLED} before accepting graph input.")


@lru_cache(maxsize=1)
def _principals(setting: str) -> dict[str, tuple[str, str, str]]:
    """Validate the entire identity map before trusting any entry."""
    try:
        configured = json.loads(setting)
    except ValueError:
        return {}
    if not isinstance(configured, dict):
        return {}
    principals = {}
    digests = set()
    for identity, entry in configured.items():
        if not _IDENTITY_PATTERN.fullmatch(identity) or not isinstance(entry, dict):
            return {}
        digest, account = entry.get(_TOKEN_DIGEST), entry.get(_ACCOUNT_ID)
        if (not isinstance(digest, str) or not _DIGEST_PATTERN.fullmatch(digest) or digest in digests
                or not isinstance(account, str) or not _ACCOUNT_PATTERN.fullmatch(account)):
            return {}
        role = entry.get(_ROLE, READER)
        if role not in (READER, REVIEWER):
            return {}
        digests.add(digest)
        principals[identity] = (digest, account, role)
    return principals


def account_for(identity: str) -> str | None:
    """Find the account for an operator-configured identity."""
    entry = _principals(os.getenv(TOKENS_ENV, "")).get(identity)
    return entry[1] if entry else None


def role_for(identity: str) -> str:
    """Read the role associated with the credential by the service operator."""
    entry = _principals(os.getenv(TOKENS_ENV, "")).get(identity)
    return entry[2] if entry else READER


def resolve_bearer(authorization: str | None, setting: str) -> tuple[str, str] | None:
    """Bind a bearer credential to the principal and account in the transport's map."""
    parts = (authorization or "").split()
    matched = None
    if len(parts) == 2 and parts[0].casefold() == _BEARER and _TOKEN_PATTERN.fullmatch(parts[1]):
        supplied = hashlib.sha256(parts[1].encode()).hexdigest()
        for identity, (digest, account, _role) in _principals(setting).items():
            if hmac.compare_digest(digest, supplied):
                matched = (identity, account)
    return matched


@auth.authenticate
async def authenticate(authorization: str | None) -> Auth.types.MinimalUserDict:
    matched = resolve_bearer(authorization, os.getenv(TOKENS_ENV, ""))
    if matched is not None:
        try:
            require_projected_tracing()
        except RuntimeError as exc:
            raise Auth.exceptions.HTTPException(503, str(exc)) from None
        return {"identity": matched[0], "is_authenticated": True}
    raise Auth.exceptions.HTTPException(401, _BAD_AUTH)


def _owner(ctx: Auth.types.AuthContext) -> dict[str, str]:
    principal = ctx.user.identity
    account = account_for(principal)
    if not ctx.user.is_authenticated or account is None:
        raise Auth.exceptions.HTTPException(403, _FORBIDDEN)
    return {OWNER_KEY: hashlib.sha256(f"{principal}:{account}".encode()).hexdigest()}


@auth.on
async def deny_unhandled(ctx: Auth.types.AuthContext, value: Any) -> bool:
    return False


@auth.on.threads.create
@auth.on.assistants.create
async def create_owned(ctx: Auth.types.AuthContext, value: dict) -> dict:
    owner = _owner(ctx)
    metadata = value.setdefault("metadata", {})
    metadata.clear()
    metadata.update(owner)
    return owner


@auth.on.threads.read
@auth.on.threads.search
@auth.on.assistants.read
@auth.on.assistants.search
async def read_owned(ctx: Auth.types.AuthContext, value: dict) -> dict:
    return _owner(ctx)


@auth.on.threads.create_run
async def run_in_owned_thread(ctx: Auth.types.AuthContext, value: dict) -> dict:
    owner = _owner(ctx)
    kwargs = value.get("kwargs", {})
    if (not value.get("thread_id") or kwargs.get("webhook")
            or value.get("if_not_exists") == "create"):
        raise Auth.exceptions.HTTPException(403, _FORBIDDEN)
    command = kwargs.get("command")
    if command is not None:
        if role_for(ctx.user.identity) != REVIEWER or not isinstance(command, dict):
            raise Auth.exceptions.HTTPException(403, _FORBIDDEN)
        if any(key != "resume" and item is not None for key, item in command.items()):
            raise Auth.exceptions.HTTPException(403, _FORBIDDEN)
        try:
            ReviewDecision.model_validate(command.get("resume"))
        except ValidationError:
            raise Auth.exceptions.HTTPException(403, _FORBIDDEN) from None
    value["metadata"].clear()
    value["metadata"].update(owner)
    return owner
