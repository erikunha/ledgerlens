"""Admit one writer per thread and recover its checkpoint and review from PostgreSQL."""

from __future__ import annotations

import re
from collections.abc import Callable
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import dataclass
from functools import partial
from threading import Lock
from uuid import uuid4

from langchain_core.messages import AIMessage, HumanMessage, messages_from_dict
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.types import Command
from langsmith import tracing_context
from psycopg import Connection
from psycopg.types.json import Jsonb

from ledgerlens.multiagent.a2a import AuditExchange, AuditTransport
from ledgerlens.multiagent.history import DEFAULT_HISTORY_CHARS, project_history
from ledgerlens.multiagent.runtime_db import configure_runtime, connect_runtime, runtime_dsn
from ledgerlens.multiagent.state import COMPLETED, READER, REVIEWER, AuditRequest, Event, Notice, Origin, Reason, digest
from ledgerlens.multiagent.supervisor import build_supervisor
from ledgerlens.multiagent.workbench import WorkbenchError

THREAD_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,95}\Z")
ACTIVE = "running"
SOURCE_CHANGED = "versao_das_fontes_incompativel"
REVIEW_EDIT = "edit"
REVIEW_REJECT = "reject"
REVIEW_ACTIONS = frozenset(("approve", REVIEW_EDIT, REVIEW_REJECT))
STRATEGIES = frozenset(("react", "plan-execute"))
PUBLIC_REVIEW_FIELDS = ("run_id", "status", "revision")


class Conflict(ValueError):
    pass


class CaseMismatch(Conflict):
    pass


class NotFound(ValueError):
    def __init__(self):
        super().__init__("recurso_indisponivel")


@dataclass(frozen=True)
class Principal:
    subject: str
    account_id: str
    role: str

    def __post_init__(self):
        if not self.subject or not self.account_id or self.role not in {READER, REVIEWER}:
            raise NotFound()


@dataclass(frozen=True)
class _Decision:
    id: str
    interrupt_id: str
    revision: int
    fingerprint: str
    action: str
    edited_text: str | None
    needs_insert: bool

    def record(self, db, run):
        if self.needs_insert:
            db.execute(
                """INSERT INTO decision (id, run, interrupt, revision, fingerprint, action, edited_text)
                   VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                (self.id, run, self.interrupt_id, self.revision, self.fingerprint, self.action, self.edited_text),
            )


class _CheckpointWorkbench:
    @staticmethod
    def resolve(_):
        raise Conflict(Reason.STALE)


def _key(principal: Principal, thread: str) -> str:
    if not isinstance(thread, str) or not THREAD_ID.fullmatch(thread):
        raise NotFound()
    return digest([principal.subject, principal.account_id, thread])


def _visible(view, principal):
    if view["status"] == Notice.WAITING and principal.role != REVIEWER:
        return {key: view[key] for key in PUBLIC_REVIEW_FIELDS}
    return view


class InvestigationService:
    def __init__(
        self, dsn: str | None, open_workbench: Callable, *, investigator=None, locale="pt-BR", model=None,
        exchange: AuditTransport | None = None, connection: Connection | None = None,
    ):
        self.dsn = runtime_dsn(dsn) if connection is None else dsn
        self._external = connection
        self._external_lock = Lock()
        self.open_workbench = open_workbench
        if investigator is None:
            from ledgerlens.multiagent.investigator import investigate_case

            investigator = investigate_case
        self.investigator = investigator
        self.locale = locale
        self.model = model
        self.exchange = AuditExchange(dsn) if exchange is None else exchange

    @contextmanager
    def _connection(self):
        if self._external is None:
            with connect_runtime(self.dsn) as conn:
                yield conn
            return
        if not self._external_lock.acquire(blocking=False):
            raise Conflict("thread_ocupada")
        try:
            configure_runtime(self._external)
            yield self._external
        finally:
            self._external_lock.release()

    @contextmanager
    def _lock(self, key):
        # Checkpoints and application writes share the session that owns the thread lock.
        with self._connection() as db:
            lock_key = f"investigation:{key}"
            row = db.execute("SELECT pg_try_advisory_lock(hashtextextended(%s, 0)) AS acquired", (lock_key,)).fetchone()
            if not row["acquired"]:
                raise Conflict("thread_ocupada")
            try:
                yield db
            finally:
                if self._external is not None and not db.closed:
                    db.execute("SELECT pg_advisory_unlock(hashtextextended(%s, 0))", (lock_key,))

    @staticmethod
    def _latest(db, key):
        return db.execute(
            "SELECT * FROM investigation WHERE scope=%s ORDER BY ordering DESC LIMIT 1", (key,)
        ).fetchone()

    def events(self, principal, thread, *, after=0, run_id=None):
        scope = _key(principal, thread)
        with self._connection() as db:
            row = self._latest(db, scope) if run_id is None else db.execute(
                "SELECT run FROM investigation WHERE scope=%s AND run=%s", (scope, run_id)
            ).fetchone()
            if row is None:
                raise NotFound()
            events = db.execute("SELECT * FROM progress WHERE run=%s AND seq>%s ORDER BY seq", (row["run"], after))
            return [
                Event(
                    run_id=e["run"], sequence=e["seq"], revision=e["revision"], event=e["notice"], origin=e["origin"]
                ).model_dump(mode="json")
                for e in events
            ]

    @staticmethod
    def _store_event(db, run, revision, notice, origin):
        row = db.execute(
            """INSERT INTO progress (run, seq, revision, notice, origin)
               SELECT %s, COALESCE(MAX(seq), 0) + 1, %s, %s, %s FROM progress WHERE run=%s
               ON CONFLICT (run, revision, notice) DO NOTHING RETURNING seq""",
            (run, revision, notice, origin, run),
        ).fetchone()
        if row is None:
            return None
        event = Event(run_id=run, sequence=row["seq"], revision=revision, event=notice, origin=origin)
        return event.model_dump(mode="json")

    def _emit(self, db, run, revision, notice, origin, callback, *, saver=None):
        # Background checkpoint writes open a pipeline on this same session.
        with saver.lock if saver is not None else nullcontext():
            event = self._store_event(db, run, revision, notice, origin)
        if event is not None and callback is not None:
            callback(event)

    @staticmethod
    def _view(row, principal):
        if row is None:
            raise NotFound()
        view = row["projection"] or {"run_id": row["run"], "status": row["status"]}
        return _visible(view, principal)

    @staticmethod
    def _check_case(row, case_id):
        if row is not None and row["case_id"] != case_id:
            raise CaseMismatch("caso_incompativel")

    def inspect(self, principal, thread, *, case_id=None):
        scope = _key(principal, thread)
        with self._connection() as db:
            row = self._latest(db, scope)
            if case_id is not None:
                self._check_case(row, case_id)
            return self._view(row, principal)

    def review_context(self, principal, thread, view, expected_version):
        """Validate the displayed evidence and recover only a durable, unacknowledged decision."""
        if principal.role != REVIEWER:
            raise NotFound()
        scope = _key(principal, thread)
        with self._connection() as db:
            row = self._latest(db, scope)
            if self._view(row, principal) != view:
                raise Conflict(Reason.STALE)
            run = row["run"]
            snapshot = PostgresSaver(db).get_tuple({"configurable": {"thread_id": run}})
            request = snapshot.checkpoint["channel_values"].get("audit_request") if snapshot else None
            if request is None or request["evidence_version"] != expected_version:
                raise Conflict(SOURCE_CHANGED)
            if view["status"] != Notice.WAITING:
                return None
            decision = db.execute(
                """SELECT action, edited_text FROM decision
                   WHERE run=%s AND interrupt=%s AND revision=%s AND fingerprint=%s AND receipt IS NULL""",
                (run, view["interrupt_id"], view["revision"], view["proposal_digest"]),
            ).fetchone()
            return (decision["action"], decision["edited_text"]) if decision else None

    def _history(self, db, scope, order, saver):
        turns = []
        size = 0
        rows = db.execute(
            """SELECT run,projection FROM investigation WHERE scope=%s AND ordering<%s
                          AND status=%s ORDER BY ordering DESC""",
            (scope, order, COMPLETED),
        )
        for row in rows:
            result = row["projection"]["result"]
            if result is None:
                continue
            item = saver.get_tuple({"configurable": {"thread_id": row["run"]}})
            stored = item.checkpoint["channel_values"].get("private_history", []) if item else []
            turn = messages_from_dict(stored) if stored else [HumanMessage(content=result["question"])]
            turn.append(AIMessage(content=result["answer"]))
            turns.append(turn)
            size += sum(len(str(m.content)) for m in turn)
            if size >= DEFAULT_HISTORY_CHARS:
                break
        return project_history([message for turn in reversed(turns) for message in turn])

    def start(
        self, principal, thread, *, case_id=None, question=None, strategy="react", request_id=None, on_event=None,
        case_bound=False,
    ):
        if not (case_id or question) or (question is not None and not 0 < len(question.strip()) <= 4000):
            raise ValueError("pergunta_invalida")
        if case_bound and not case_id:
            raise ValueError("caso_obrigatorio")
        if strategy not in STRATEGIES:
            raise ValueError("estrategia_invalida")
        if request_id is not None and (not isinstance(request_id, str) or not THREAD_ID.fullmatch(request_id)):
            raise ValueError("pedido_invalido")
        scope = _key(principal, thread)
        fingerprint = digest([case_id, question, strategy])
        with self._lock(scope) as db:
            row = self._latest(db, scope)
            if case_bound and row is not None:
                self._check_case(row, case_id)
                if row["status"] != ACTIVE:
                    return self._view(row, principal)
                # A case link returns to the recorded run even if another client started it.
                question, fingerprint, request_id = row["question"], row["fingerprint"], row["request_id"]
            elif request_id is not None:
                prior = db.execute(
                    "SELECT * FROM investigation WHERE scope=%s AND request_id=%s", (scope, request_id)
                ).fetchone()
                if prior is not None:
                    if prior["fingerprint"] != fingerprint:
                        raise Conflict("pedido_incompativel")
                    if prior["status"] != ACTIVE:
                        return self._view(prior, principal)
                    row = prior
            if row and row["status"] == Notice.WAITING:
                raise Conflict("thread_ocupada")
            if row and row["status"] == ACTIVE and (row["fingerprint"], row["request_id"]) != (fingerprint, request_id):
                raise Conflict("thread_ocupada")
            with self.open_workbench(case_id=case_id, question=question, account_id=principal.account_id) as bench:
                if not row or row["status"] != ACTIVE:
                    order = row["ordering"] + 1 if row else 1
                    row = db.execute(
                        """INSERT INTO investigation (run, scope, ordering, question, case_id, strategy,
                                                       status, fingerprint, request_id)
                           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
                        (uuid4().hex, scope, order, question, case_id, strategy, ACTIVE, fingerprint, request_id),
                    ).fetchone()
                self._emit(db, row["run"], 1, Notice.START, Origin.SUPERVISOR, on_event)
                return self._drive(db, row, principal, bench, on_event=on_event)

    def review(
        self, principal, thread, interrupt_id, revision, action, edited_text=None, *,
        on_event=None, validate_scope=None,
    ):
        if principal.role != REVIEWER:
            raise NotFound()
        if action not in REVIEW_ACTIONS:
            raise ValueError("decisao_invalida")
        if action == REVIEW_EDIT and (not isinstance(edited_text, str) or not 0 < len(edited_text.strip()) <= 8000):
            raise ValueError("edicao_invalida")
        if action != REVIEW_EDIT and edited_text is not None:
            raise ValueError("edicao_inesperada")
        scope = _key(principal, thread)
        decision_id = digest([scope, interrupt_id, revision, action, edited_text])
        with self._lock(scope) as db:
            row = self._latest(db, scope)
            if row is None:
                raise NotFound()
            prior = db.execute(
                """SELECT d.id, d.run, d.receipt FROM decision d JOIN investigation i ON i.run=d.run
                   WHERE i.scope=%s AND d.interrupt=%s""",
                (scope, interrupt_id),
            ).fetchone()
            if prior:
                if prior["id"] != decision_id:
                    raise Conflict(Reason.STALE)
                if prior["receipt"] is not None:
                    return prior["receipt"]
                if prior["run"] != row["run"]:
                    raise Conflict(Reason.STALE)
            view = self._view(row, principal)
            if (view.get("status"), view.get("interrupt_id"), view.get("revision")) != (
                Notice.WAITING,
                interrupt_id,
                revision,
            ):
                raise Conflict(Reason.STALE)
            if validate_scope is not None:
                validate_scope(case_id=row["case_id"], account_id=principal.account_id)
            decision = _Decision(
                decision_id, interrupt_id, revision, view["proposal_digest"], action, edited_text, prior is None
            )
            return self._drive(db, row, principal, None, decision=decision, on_event=on_event)

    @staticmethod
    def _read_decision(db, saver, decision_id: str, run: str, request: AuditRequest):
        with saver.lock:
            rec = db.execute(
                """SELECT * FROM decision WHERE id=%s AND run=%s AND revision=%s AND fingerprint=%s""",
                (decision_id, run, request.revision, request.proposal_digest),
            ).fetchone()
        if rec is None:
            raise Conflict("decisao_nao_autorizada")
        return rec

    def _drive(self, db, row, principal, bench, *, decision=None, on_event=None):
        run = row["run"]
        config = {"configurable": {"thread_id": run}}
        with tracing_context(enabled=False), ExitStack() as resources:
            saver = PostgresSaver(db)
            make_flow = partial(
                build_supervisor,
                investigator=self.investigator,
                exchange=self.exchange,
                identity=(principal.subject, principal.account_id),
                read_decision=partial(self._read_decision, db, saver),
                locale=self.locale,
                checkpointer=saver,
                model=self.model,
            )
            flow = make_flow(
                workbench=bench if bench is not None else _CheckpointWorkbench(),
                history=self._history(db, row["scope"], row["ordering"], saver) if bench is not None else (),
            )
            snap = flow.get_state(config)
            entry = None
            advance = not snap.values or (snap.next and not snap.interrupts)
            previous_request = snap.values.get("audit_request")
            if decision is not None:
                if (
                    previous_request is not None
                    and tuple(item.id for item in snap.interrupts) == (decision.interrupt_id,)
                    and (previous_request["revision"], previous_request["proposal_digest"]) == (
                        decision.revision, decision.fingerprint
                    )
                ):
                    entry, advance = Command(resume=decision.id), True
                elif decision.needs_insert or not any(
                    revision == decision.revision and notice == Notice.REVIEWED
                    for revision, notice, _ in snap.values.get("notices", ())
                ):
                    raise Conflict(Reason.STALE)
                elif not snap.interrupts and "envelope" not in snap.values:
                    # The review can be durable before the next checkpoint is written.
                    advance = True

                if advance and decision.action != REVIEW_REJECT:
                    try:
                        bench = resources.enter_context(self.open_workbench(
                            case_id=row["case_id"], question=row["question"], account_id=principal.account_id,
                        ))
                    except (WorkbenchError, OSError):
                        # A source outage leaves the same action available for retry.
                        decision.record(db, run)
                        raise
                    flow = make_flow(workbench=bench)

            if (
                previous_request
                and bench is not None
                and previous_request["evidence_version"] != bench.evidence_version
            ):
                raise Conflict(SOURCE_CHANGED)
            if decision is not None:
                decision.record(db, run)
            elif not snap.values:
                entry = {
                    "run_id": run,
                    "case_id": bench.case_id or run,
                    "question": bench.question,
                    "strategy": row["strategy"],
                    "revision": 1,
                    "notices": [],
                }
            if advance:
                for update in flow.stream(entry, config, stream_mode="updates", durability="sync"):
                    for part in update.values():
                        if isinstance(part, dict):
                            for revision, notice, origin in part.get("notices", ()):
                                if notice != Notice.END:
                                    self._emit(db, run, revision, notice, origin, on_event, saver=saver)
            snap = flow.get_state(config)
        for revision, notice, origin in snap.values["notices"]:
            if notice != Notice.END:
                self._emit(db, run, revision, notice, origin, on_event)
        if snap.interrupts:
            request = AuditRequest.model_validate(snap.values["audit_request"])
            view = {
                "run_id": run,
                "status": Notice.WAITING.value,
                "revision": request.revision,
                "interrupt_id": snap.interrupts[0].id,
                "proposal_digest": request.proposal_digest,
                "proposal": request.proposal,
                "evidence_ids": request.evidence_refs,
                "pending": snap.values["consensus"]["reasons"],
            }
        else:
            view = snap.values["envelope"]
        # A reader can only see the transition once the matching projection and receipt commit.
        with db.transaction():
            projection = Jsonb(view)
            db.execute(
                "UPDATE investigation SET projection=%s, status=%s WHERE run=%s", (projection, view["status"], run)
            )
            if decision is not None:
                db.execute("UPDATE decision SET receipt=%s WHERE id=%s", (projection, decision.id))
            transition = Notice.WAITING if snap.interrupts else Notice.END
            event = self._store_event(db, run, view["revision"], transition, Origin.SUPERVISOR)
        if event is not None and on_event is not None:
            on_event(event)
        return _visible(view, principal)
