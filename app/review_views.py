"""Render the investigation from public progress and scoped evidence, without exposing agent messages."""

import json
from enum import IntEnum
from html import escape

from app.language import EN, PT
from ledgerlens.multiagent.profile import bundled_resource
from ledgerlens.multiagent.service import ACTIVE
from ledgerlens.multiagent.state import COMPLETED, WITH_PENDING, Notice, Reason

_PROFILE_ROOT = bundled_resource("review_panel.json").parent.parent
CATALOGS = {
    lang: json.loads((_PROFILE_ROOT / lang / "review_panel.json").read_text(encoding="utf-8")) for lang in (PT, EN)
}
# Labels of the settled review. They sit beside the catalogue files in profiles/*/review_panel.json and merge
# into the same mapping, so every caller reads them the same way.
_OUTCOME_LABELS = {
    PT: {
        "published": "Resposta publicada",
        "published_info": (
            "Só os achados verificados são publicados. O registro original da investigação está em português."
        ),
        "left_pending": "Ficou pendente",
        "rejected_none": "Parecer rejeitado. Nenhuma resposta foi publicada.",
        "reaudit": "Resultado da nova auditoria",
        "reaudit_clean": "A nova auditoria não encontrou pendências.",
    },
    EN: {
        "published": "Published response",
        "published_info": "Only verified findings are published. The original investigation record is in Portuguese.",
        "left_pending": "Left open",
        "rejected_none": "Findings rejected. No response was published.",
        "reaudit": "Result of the new audit",
        "reaudit_clean": "The new audit found no open issues.",
    },
}
for _lang, _extra in _OUTCOME_LABELS.items():
    CATALOGS[_lang].update(_extra)
LABELS = CATALOGS[PT]
FINAL = {COMPLETED, WITH_PENDING}
STYLE = """
<style>
.st-key-review-top h1 {font-size:1.6rem; letter-spacing:-.04em; padding:0; line-height:1.25}
.st-key-review-top,.st-key-review-body {color:#192741}
.st-key-review-top {padding-bottom:12px;border-bottom:1px solid #e1e6ef}
.st-key-review-top [data-testid=stVerticalBlock],.st-key-review-body [data-testid=stVerticalBlock] {gap:.65rem}
.st-key-review-body [data-testid=stColumn]:first-child {overflow:visible}
.st-key-review-body [data-testid=stColumn]:has(.st-key-review-rail) {border-right:1px solid #e1e6ef;
 padding-right:1.5rem;position:sticky;top:1rem;align-self:flex-start}
.st-key-review-body .st-key-reject button,.st-key-review-body .st-key-confirm_reject button {color:#982d30}
.st-key-review-body .st-key-reject button:hover,.st-key-review-body .st-key-confirm_reject button:hover {
 border-color:#982d30;background:#fff3f3}
.ll-flow,.ll-case {font-size:1rem;color:#182338;line-height:1.42;overflow-wrap:anywhere}
.ll-case h2,.ll-flow h2 {padding:0;margin:0;font-size:1.42rem;letter-spacing:-.035em;line-height:1.3}
.ll-flow h2 {font-size:1.17rem}
.ll-case .ll-heading {display:flex;align-items:baseline;justify-content:space-between;gap:.6rem;flex-wrap:wrap}
.ll-heading span {font-weight:600;color:#49596f;font-size:.9rem;white-space:nowrap}
.ll-flow header {display:flex;align-items:center;justify-content:space-between;gap:.5rem}
.ll-flow header span,.ll-question,.ll-case p {color:#49596f}
.ll-flow header span {font-size:.87rem}
.ll-flow ol {list-style:none;margin:.9rem 0 0;padding:0}
.ll-flow li {display:flex;position:relative;gap:.72rem;margin:0;padding:0 0 1rem}
.ll-flow li:last-child {padding-bottom:.35rem}
.ll-flow li:not(:last-child):before {position:absolute;content:"";top:1.6rem;bottom:0;left:.9rem;
 width:1px;background:#d6dfe9}
.ll-flow b {display:grid;place-items:center;width:1.85rem;height:1.85rem;border-radius:50%;position:relative;
 flex:none;color:#4d5f75;background:#eef1f5;font-size:.85rem}
.ll-flow strong,.ll-flow small {display:block}
.ll-flow small {color:#516177;font-size:.86rem;font-weight:600}
.ll-flow .done b {background:#e2f3ed;color:#195b4c}
.ll-flow .done small {color:#205b50}
.ll-flow .active b {background:#2b52bd;color:white}
.ll-flow .active small,.ll-flow .active strong {color:#2449ad}
.ll-flow .gap small {color:#8a500a}
.ll-flow p {margin:.22rem 0 0;font-size:.94rem;color:#435169;line-height:1.38}
.ll-case p {margin:.35rem 0 0;line-height:1.45}
.ll-case table {border-collapse:collapse;width:100%;font-size:.97rem;margin:.5rem 0 0;font-variant-numeric:tabular-nums}
.ll-case th,.ll-case td {text-align:right;border:0;border-bottom:1px solid #dfe5ed;padding:.4rem 0}
.ll-case th {color:#49596f;font-size:.85rem;font-weight:600}
.ll-case :is(th,td):first-child {text-align:left}
.ll-case tfoot td {border:0;font-size:1.08rem;font-weight:650}
.ll-case tfoot td:last-child {color:#193d80;font-size:1.27rem}
.ll-note {padding:.65rem .85rem;background:#fff6df;border-radius:.55rem;color:#644010;margin-top:.5rem}
.ll-plain {padding:.65rem .85rem;background:#f4f6fa;border-radius:.55rem;color:#182338;margin:.6rem 0}
.ll-plain p {margin:.18rem 0 0;color:#49596f;font-size:.95rem;line-height:1.55}
.ll-note.success {background:#eaf6f0;color:#165345}
.ll-note p {margin:.18rem 0 0;color:inherit;font-size:.95rem}
.ll-question {line-height:1.5}
.ll-record,.ll-sources {font-size:1rem;line-height:1.57;overflow-wrap:anywhere;color:var(--text-color)}
.ll-record section {margin:0 0 1.15rem}
.ll-record section:last-child {margin:0}
.ll-record header {display:flex;align-items:center;gap:.5rem;flex-wrap:wrap;margin-bottom:.4rem}
.ll-record h4 {padding:1rem 0 .4rem;border-top:1px solid #dce4ee;font-size:1.05rem}
.ll-record p {max-width:68ch;margin:.35rem 0;white-space:pre-wrap}
.ll-reference,.ll-sources li>span {color:#204997;background:#edf3ff;font-size:.86rem;
 font-weight:600;border-radius:.35rem;padding:.1rem .45rem}
.ll-field {display:flex;align-items:baseline;justify-content:space-between;gap:.35rem 1rem;
 padding:.45rem 0;flex-wrap:wrap;border-bottom:1px solid #e2e8f0;font-variant-numeric:tabular-nums}
.ll-field span {flex:1 1 16rem}
.ll-field b {font-weight:600}
ol.ll-sources {margin:0;padding:0;list-style:none}
.ll-sources li {display:flex;gap:.8rem;align-items:flex-start;padding:.65rem 0;border-bottom:1px solid #e2e8f0}
.ll-sources li:last-child {border:0}
.ll-sources li>div {min-width:0}
.ll-sources code {display:block;padding:0;background:transparent;color:inherit;white-space:normal;
 overflow-wrap:anywhere;font-size:.88rem}
.ll-flow small {font-size:.94rem}
.ll-flow p {line-height:1.5}
.ll-case th {font-size:.93rem}
.ll-note p {line-height:1.55}
@media(max-width:540px) {
.ll-field {display:grid;gap:.1rem}
.ll-record p {font-size:.97rem}
}
.st-key-case-state .ll-case {background:#f0f5ff;border:1px solid #c6d8fb;padding:.7rem 1rem;border-radius:.4rem}
.st-key-case-state .ll-heading h2 {font-size:1.18rem}
.st-key-case-state .ll-heading span {color:#25458b}
.st-key-case-state .ll-case p {margin-top:.2rem}
.st-key-review-verdict .ll-case table {margin-top:0}
@media(max-width:780px) {
.st-key-review-body [data-testid=stColumn]:has(.st-key-review-rail) {padding:0;border:0}
.st-key-review-body [data-testid=stHorizontalBlock]:has(.st-key-review-rail) {flex-wrap:wrap;gap:.7rem}
.st-key-review-body [data-testid=stColumn]:has(.st-key-review-rail),
.st-key-review-body [data-testid=stColumn]:has(.st-key-review-verdict) {width:100%!important;flex:1 1 100%!important}
.st-key-review-body [data-testid=stColumn]:has(.st-key-review-rail) {position:static}
.ll-flow {padding:.5rem 0;border-bottom:1px solid #dde4eb}
.ll-flow ol {display:grid;grid-template-columns:1fr 1fr;gap:.4rem;margin:.35rem 0 0}
.ll-flow li {gap:.35rem;padding:0}
.ll-flow li:before,.ll-flow p {display:none}
.ll-flow b {width:1.3rem;height:1.3rem;font-size:.72rem}
.ll-flow strong {font-size:.8rem}
.ll-flow small {font-size:.75rem;line-height:1.2}
.ll-case table {font-size:.83rem}
.ll-case th {font-size:.75rem}
.ll-case td,.ll-case th {padding:.4rem .1rem}
.ll-case h2 {font-size:1.23rem}
.ll-case tfoot td,.ll-case tfoot td:last-child {font-size:1rem}
.ll-case table {table-layout:fixed}
.ll-case th,.ll-case td {overflow-wrap:normal;word-break:normal}
.ll-case th:first-child {width:26%}
.ll-case th:last-child {width:28%}
.ll-case td {overflow-wrap:anywhere}
}
</style>
"""


class Step(IntEnum):
    SUPERVISOR = 0
    INVESTIGATOR = 1
    AUDITOR = 2
    HUMAN = 3


def progress(events, *, labels=LABELS):
    stage = {
        Notice.START: "investigating",
        Notice.DELEGATED: "auditing",
        Notice.AUDITED: "consolidating",
        Notice.REVIEWED: "saving",
    }
    return summary(labels[stage.get(events[-1]["event"], "running")], labels=labels)


def reviewed(view, events):
    return any(e["revision"] == view["revision"] and e["event"] == Notice.REVIEWED for e in events)


def outcome(view, events):
    """A rejected decision and a partial approval share the same service status."""
    if not view:
        return "initial"
    status = view["status"]
    if status == ACTIVE:
        return "interrupted"
    if status == Notice.WAITING:
        if not view.get("interrupt_id"):
            return "review_open"
        return "auditor_missing" if Reason.UNAVAILABLE in view["pending"] else "waiting"
    if status not in FINAL:
        return "status_error"
    if Reason.REJECTED in view["pending"]:
        return "rejected"
    if not reviewed(view, events):
        return "completed" if status == COMPLETED else "closed"
    if not view.get("result"):
        return "no_answer"
    return "approved" if status == COMPLETED else "partial"


def timeline(view, events, *, running=False, blocked=False, labels=LABELS):
    status = view.get("status")
    revision = max([view.get("revision", 1), *(e["revision"] for e in events)])
    current = {e["event"] for e in events if e["revision"] == revision}
    finished = status in FINAL
    waiting = status == Notice.WAITING
    phase = "ready"
    if blocked:
        phase = "blocked"
    elif running:
        phase = "running_short"
    elif finished:
        phase = "done"
    elif waiting or status == ACTIVE:
        phase = "paused"

    complete = [
        any(e["event"] == Notice.START for e in events),
        any(e["event"] == Notice.INVESTIGATED for e in events),
        Notice.AUDITED in current,
        Notice.REVIEWED in current,
    ]
    items = []
    for index, (name, done) in enumerate(zip(labels["roles"], complete, strict=True)):
        state = "done" if done else "idle"
        detail = labels["step_detail"][index] if done else ""
        if (
            not blocked
            and not done
            and (
                (index == Step.HUMAN and waiting and not running)
                or (running and index == Step.INVESTIGATOR and complete[Step.SUPERVISOR])
                or (running and index == Step.AUDITOR and Notice.DELEGATED in current)
            )
        ):
            state = "active"
        label = labels["step_" + state][index]
        if index == Step.AUDITOR and not running:
            if Reason.UNAVAILABLE in view.get("pending", []):
                state, label = "gap", labels["auditor_missing"]
            elif done and set(view.get("pending", [])) - {Reason.REJECTED}:
                state, label = "done gap", labels["auditor_gap"]
            elif done and revision > 1:
                label = labels["updated"].format(revision=revision)
        if index == Step.HUMAN:
            if waiting and not view.get("interrupt_id") and not running:
                label = labels["review_open"]
            elif done:
                detail = labels["confirmed"]
            elif finished:
                label = labels["automatic" if status == COMPLETED else "no_review"]
            elif waiting and not running:
                detail = labels["step_detail"][index]
        body = f"<p>{escape(detail)}</p>" if detail else ""
        items.append(
            f'<li class="{state}"><b>{index + 1}</b><div><strong>{escape(name)}</strong>'
            f"<small>{escape(label)}</small>{body}</div></li>"
        )
    return (
        f'<section class="ll-flow" aria-live="polite"><header><h2>{labels["flow"]}</h2>'
        f"<span>{labels[phase]}</span></header><ol>{''.join(items)}</ol></section>"
    )


def summary(title, body="", *, revision=None, labels=LABELS):
    message = f"<p>{escape(body)}</p>" if body else ""
    meta = f"<span>{labels['revision'].format(revision=int(revision))}</span>" if revision else ""
    heading = f'<div class="ll-heading"><h2>{escape(title)}</h2>{meta}</div>'
    return f'<div class="ll-case" role="status">{heading}{message}</div>'


def note(title, body, *, success=False):
    style = "success" if success else ""
    return (
        f'<div class="ll-case"><div class="ll-note {style}"><strong>{escape(title)}</strong>'
        f"<p>{escape(body)}</p></div></div>"
    )


SETTLED = {"approved", "partial"}


def neutral(title, body="", *, labels=LABELS, record=""):
    """Plain information that is not a review alert: what was published, what stayed open, what was rejected."""
    message = f"<p>{escape(body)}</p>" if body else ""
    return f'<div class="ll-case"><div class="ll-plain"><strong>{escape(title)}</strong>{message}{record}</div></div>'


def published(answer, refs, *, labels=LABELS):
    """The response that left the review: the validated claims the audit kept, nothing the auditor rejected."""
    from ledgerlens.multiagent.locale_data import text

    # The unproven lines of the answer belong to the open part, which is listed apart from what was published.
    unproven = tuple(text("missing_information", locale) + ": " for locale in (PT, EN))
    kept = "\n".join(line for line in answer.splitlines() if not line.startswith(unproven))
    record = review_record(kept, refs, labels=labels)
    return neutral(labels["published"], labels["published_info"], record=record)


def left_open(pending, *, labels=LABELS, missing_date=None):
    reasons = []
    if missing_date:
        reasons.append(labels["missing_body"].format(date=missing_date))
    reasons.extend(labels["reasons"].get(code, code) for code in dict.fromkeys(pending))
    return neutral(labels["left_pending"], " ".join(reasons))


def comparison(facts, *, labels=LABELS, notes=True):
    values = {key: escape(str(value)) for key, value in facts.items()}
    headings = "".join(f'<th scope="col">{labels[key]}</th>' for key in ("operation", "date", "rate", "amount"))
    rows = ""
    for operation, prefix in (("payment", "paid"), ("refund", "refunded")):
        rate = values[prefix + "_rate"].split()[0]
        rows += (
            f"<tr><td>{labels[operation]}</td><td>{values[prefix + '_on']}</td>"
            f"<td>{rate}</td><td>{values[prefix]}</td></tr>"
        )
    markup = (
        f'<div class="ll-case"><table aria-label="{values["transaction_id"]}"><thead><tr>{headings}</tr></thead>'
        f'<tbody>{rows}</tbody><tfoot><tr><td colspan="3">{labels["difference"]}</td>'
        f"<td>{values['gap']}</td></tr></tfoot></table></div>"
    )
    if not notes:
        return markup
    if facts["missing_rate"]:
        markup += note(labels["missing_title"], labels["missing_body"].format(date=facts["refunded_on"]))
    elif "reference_rate" in facts:
        markup += note(labels["calculation"], labels["breakdown"].format(**facts), success=True)
    return markup


def _source_name(ref, labels):
    names = labels["source_types"]
    return names.get(ref.partition(":")[0], names["other"])


def source_list(refs, *, labels=LABELS):
    rows = "".join(
        f"<li><span>{index}</span><div><strong>{escape(_source_name(ref, labels))}</strong>"
        f"<code>{escape(ref)}</code></div></li>"
        for index, ref in enumerate(refs, 1)
    )
    return f'<ol class="ll-sources">{rows}</ol>'


def _claim_groups(answer, refs):
    """Only abbreviate citations that exactly match the investigation's evidence."""
    from ledgerlens.multiagent.locale_data import text

    pending = tuple(text("missing_information", locale) + ": " for locale in (PT, EN))
    groups = []
    for line in answer.splitlines():
        body, marker, tail = line.rpartition(" [")
        ids = tuple(tail[:-1].split()) if marker and tail.endswith("]") else ()
        if ids and all(ref in refs for ref in ids):
            group = ids
        elif line.startswith(pending):
            group = None
            body = line.partition(": ")[2]
        else:
            group, body = (), line
        if not groups or groups[-1][0] != group:
            groups.append((group, []))
        groups[-1][1].append(body)
    return groups


def review_record(answer, refs, *, labels=LABELS):
    numbers = {ref: index for index, ref in enumerate(refs, 1)}
    sections = []
    original = ' lang="pt-BR"' if labels is CATALOGS[EN] else ""
    groups = _claim_groups(answer, numbers)
    for index, (ids, lines) in enumerate(groups):
        if ids is None:
            title = labels["pending"]
        elif ids:
            title = _source_name(ids[0], labels)
        else:
            title = ""
        badges = "".join(f'<span class="ll-reference">{labels["reference"]} {numbers[ref]}</span>' for ref in ids or ())
        heading = f"<header><strong>{escape(title)}</strong>{badges}</header>" if title else ""
        content = []
        next_ids = groups[index + 1][0] if index + 1 < len(groups) else ()
        if ids == () and next_ids and next_ids[0].startswith("policy:") and len(lines) == 1:
            sections.append(f"<h4{original}>{escape(lines[0])}</h4>")
            continue
        for line in lines:
            language = original
            if ids is None and line in labels["pending_explanations"]:
                language = ""
                line = labels["pending_explanations"][line]
            key, sep, value = line.partition(": ")
            if ids and sep and len(key) <= MAX_FIELD_LABEL:
                content.append(
                    f'<div class="ll-field"{language}><span>{escape(key)}</span><b>{escape(value)}</b></div>'
                )
            else:
                content.append(f"<p{language}>{escape(line)}</p>")
        sections.append(f"<section>{heading}{''.join(content)}</section>")
    return f'<div class="ll-record">{"".join(sections)}</div>'


MAX_FIELD_LABEL = 72
