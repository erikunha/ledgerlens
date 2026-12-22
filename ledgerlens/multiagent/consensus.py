"""Weight independent, revision-bound votes and keep a source failure from authorizing publication."""

from ledgerlens.multiagent.state import AuditOpinion, AuditRequest, Consensus, Reason, Vote

INVESTIGATOR_WEIGHT = 1
AUDITOR_WEIGHT = 2


def decide(request: AuditRequest, investigator: Vote | None, auditor: AuditOpinion | None) -> Consensus:
    reasons: list[Reason] = []
    if auditor is None or investigator is None:
        reasons.append(Reason.UNAVAILABLE)
    elif any(
        getattr(request, key) != getattr(auditor, key)
        for key in ("case_id", "revision", "proposal_digest", "evidence_version")
    ):
        reasons.append(Reason.STALE)
        auditor = None
    if auditor:
        reasons.extend(f.code for f in auditor.findings)
        if auditor.vote == Vote.RELEASE and (not auditor.evidence_ids or not request.claims):
            reasons.append(Reason.MISSING)
        if auditor.vote == Vote.ESCALATE:
            reasons.append(auditor.reason_code)
    votes = [(investigator, INVESTIGATOR_WEIGHT), (auditor.vote if auditor else None, AUDITOR_WEIGHT)]
    release_points = sum(w for vote, w in votes if vote == Vote.RELEASE)
    escalate_points = sum(w for vote, w in votes if vote == Vote.ESCALATE)
    return Consensus(
        release_points=release_points,
        escalate_points=escalate_points,
        release=not reasons and release_points >= AUDITOR_WEIGHT and release_points > escalate_points,
        reasons=list(dict.fromkeys(reasons)),
    )
