"""Bind the shared dossier, votes and public progress to one exact revision without exposing model messages."""

from __future__ import annotations

import hashlib
import json
from enum import StrEnum
from typing import Literal

from pydantic import Field

from ledgerlens.schemas import Claim, InvestigationResult, Strict

READER = "reader"
REVIEWER = "reviewer"
COMPLETED = "completed"
WITH_PENDING = "encerrado_com_pendencias"


class Vote(StrEnum):
    RELEASE = "liberar"
    ESCALATE = "escalar"


class Origin(StrEnum):
    SUPERVISOR = "supervisor"
    INVESTIGATOR = "investigator"
    AUDITOR = "auditor"
    REVIEW = "review"


class Notice(StrEnum):
    START = "investigacao_iniciada"
    INVESTIGATED = "investigacao_recebida"
    DELEGATED = "auditoria_delegada"
    AUDITED = "auditoria_recebida"
    WAITING = "aguardando_revisao"
    REVIEWED = "revisao_registrada"
    END = "execucao_encerrada"


class Reason(StrEnum):
    VERIFIED = "fontes_verificadas"
    MISSING = "fonte_ausente"
    FACT = "afirmacao_sem_suporte"
    NUMBER = "valor_ou_unidade_incompativel"
    ANSWER = "texto_sem_suporte"
    INTENT = "pergunta_sem_resposta"
    AUTHORITY = "promessa_indevida"
    SOURCE_GAP = "evidencia_insuficiente"
    UNAVAILABLE = "auditoria_indisponivel"
    STALE = "revisao_incompativel"
    REJECTED = "rejeitado_pelo_operador"


class Revision(Strict):
    schema_version: Literal["1"] = "1"
    case_id: str
    revision: int = Field(ge=1)
    proposal_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    evidence_version: str


class AuditRequest(Revision):
    question: str
    proposal: str
    claims: list[Claim]
    evidence_refs: list[str]
    missing_information: list[str]


class Finding(Strict):
    code: Reason
    claim_id: str | None = None
    evidence_ids: list[str] = Field(default_factory=list)


class AuditOpinion(Revision):
    vote: Vote
    reason_code: Reason
    evidence_ids: list[str]
    findings: list[Finding]


class Consensus(Strict):
    rule_version: Literal["1"] = "1"
    release_points: int
    escalate_points: int
    release: bool
    reasons: list[Reason]


class Event(Strict):
    schema_version: Literal["1"] = "1"
    run_id: str
    sequence: int = Field(ge=1)
    revision: int = Field(ge=1)
    event: Notice
    origin: Origin


class Envelope(Strict):
    schema_version: Literal["1"] = "1"
    run_id: str
    revision: int = Field(ge=1)
    status: Literal["completed", "encerrado_com_pendencias"]
    result: InvestigationResult | None
    consensus: Consensus | None = None
    pending: list[Reason] = Field(default_factory=list)


def digest(value: object) -> str:
    data = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(data.encode()).hexdigest()


def _claim_wire(claims: list[Claim]) -> list[dict]:
    wire = []
    for claim in claims:
        fields = claim.model_dump(mode="json")
        fields["evidence_ids"] = sorted(set(fields["evidence_ids"]))
        if claim.numeric:
            if not claim.numeric.expected.is_finite() or not claim.numeric.tolerance.is_finite():
                raise ValueError("invalid_decimal")
            for key in ("expected", "tolerance"):
                fields["numeric"][key] = format(getattr(claim.numeric, key).normalize(), "f")
        wire.append(fields)
    return wire


def bound_digest(request: AuditRequest, account_id: str) -> str:
    fields = request.model_dump(mode="json", exclude={"schema_version", "proposal_digest"})
    fields["claims"] = _claim_wire(request.claims)
    return digest({"version": request.schema_version, "account": account_id, **fields})


def dossier(
    result: InvestigationResult, *, account_id: str, case_id: str, revision: int, evidence_version: str
) -> AuditRequest:
    refs = sorted({item.id for item in result.evidence})
    fields = dict(
        case_id=case_id,
        revision=revision,
        evidence_version=evidence_version,
        question=result.question,
        proposal=result.answer,
        claims=_claim_wire(result.claims),
        evidence_refs=refs,
        missing_information=list(dict.fromkeys(result.missing_information)),
    )
    return AuditRequest(proposal_digest=digest({"version": "1", "account": account_id, **fields}), **fields)
