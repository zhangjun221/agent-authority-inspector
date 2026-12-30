"""Single-use follow-on approvals for trusted local hosts.

No worker can reclaim a pending attempt. Obtaining a receipt and dispatching
are host operations, never performed while holding a ledger transaction.
"""
from __future__ import annotations

import json
import os
import sqlite3
import time
import uuid
from contextlib import closing, contextmanager
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from .revalidation import Approval, recheck


@dataclass(frozen=True)
class Permit:
    ticket: str
    parent: str
    scope: Approval


@dataclass(frozen=True)
class Verified:
    """Only a trusted verifier may attest an effect of this exact attempt."""
    ticket: str
    reference: str
    action: str
    target: str
    revision: str


@dataclass(frozen=True)
class NonExecution:
    """Trusted endpoint assertion. Absence or temporary failure is insufficient."""
    permit: Permit
    destination: str
    reference: str
    reason: str
    final: bool = False
    fenced: bool = False


def _label(value):
    if type(value) is not str or not value.strip():
        raise ValueError("missing identity or ticket")
    return value


def _scope_data(scope):
    if not isinstance(scope, Approval):
        raise ValueError("expected an approval scope")
    return json.dumps(dict(action=scope.action, target=scope.target, subject=scope.subject,
                           revision=scope.revision, issued=scope.issued, expires=scope.expires,
                           facts=dict(scope.facts)), sort_keys=True)


def _permit(row):
    return Permit(row["ticket"], row["parent"], Approval(**json.loads(row["scope"])))


class Continuations:
    """One durable database per host. The host supplies a stable parent key,
    the original scope constraints and authenticated human identities.
    """
    def __init__(self, path):
        self.path = Path(path).resolve()

    @classmethod
    def create(cls, path):
        store = cls(path)
        os.close(os.open(store.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        with store._transaction() as db:
            db.execute("""CREATE TABLE approvals(
                seq INTEGER PRIMARY KEY, ticket TEXT UNIQUE NOT NULL, parent TEXT NOT NULL,
                prior TEXT, revision TEXT NOT NULL, scope TEXT NOT NULL, state TEXT NOT NULL,
                operator TEXT, receipt TEXT UNIQUE, destination TEXT, UNIQUE(parent,revision))""")
            db.execute("""CREATE UNIQUE INDEX active_parent ON approvals(parent)
                          WHERE state NOT IN ('stale','not_applied')""")
            db.execute("""CREATE TABLE timeline(
                seq INTEGER PRIMARY KEY, ticket TEXT NOT NULL, event TEXT NOT NULL,
                actor TEXT NOT NULL, at_ns INTEGER NOT NULL, detail TEXT NOT NULL)""")
        return store

    @staticmethod
    def _closed(db, parent):
        return db.execute("""SELECT * FROM approvals WHERE parent=? AND state='not_applied'
                             ORDER BY seq DESC LIMIT 1""", (parent,)).fetchone()

    @contextmanager
    def _transaction(self, read=False):
        uri = self.path.as_uri() + ("?mode=ro" if read else "?mode=rw")
        with closing(sqlite3.connect(uri, uri=True, isolation_level=None, timeout=10)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN" if read else "BEGIN IMMEDIATE")
            try:
                yield db
                db.commit()
            finally:
                if db.in_transaction:
                    db.rollback()

    @staticmethod
    def _event(db, ticket, event, actor, reasons=()):
        db.execute("INSERT INTO timeline(ticket,event,actor,at_ns,detail) VALUES(?,?,?,?,?)",
                   (ticket, event, _label(actor), time.time_ns(), json.dumps(reasons)))

    @staticmethod
    def _row(db, ticket):
        return db.execute("SELECT * FROM approvals WHERE ticket=?", (_label(ticket),)).fetchone()

    def request(self, parent, scope, requester, *, prior=None):
        """Only drift before dispatch or proven non-execution permits a fresh review."""
        bound = _scope_data(scope)
        _label(parent)
        with self._transaction() as db:
            last = db.execute("SELECT * FROM approvals WHERE parent=? ORDER BY seq DESC LIMIT 1",
                              (parent,)).fetchone()
            if last:
                old = _permit(last).scope
                if last["ticket"] != prior or last["state"] not in ("stale", "not_applied"):
                    raise ValueError("parent already has a live or final decision")
                if (scope.action, scope.subject, scope.target) != (old.action, old.subject, old.target):
                    raise ValueError("different action, subject or target")
                closed = self._closed(db, parent)
                if closed and (scope.facts != _permit(closed).scope.facts or scope.issued <= old.issued):
                    raise ValueError("new approval must be later and retain the proven scope")
                if scope.issued < old.issued or db.execute(
                    "SELECT 1 FROM approvals WHERE parent=? AND revision=?", (parent, scope.revision)
                ).fetchone():
                    raise ValueError("old revision")
            elif prior is not None:
                raise ValueError("unrelated prior approval")
            ticket = uuid.uuid4().hex
            db.execute("""INSERT INTO approvals(ticket,parent,prior,revision,scope,state)
                          VALUES(?,?,?,?,?,'requested')""", (ticket, parent, prior, scope.revision, bound))
            self._event(db, ticket, "requested", requester)
            return ticket

    def _advance(self, ticket, stage, actor, current, destination=None):
        with self._transaction() as db:
            row = self._row(db, ticket)
            if not row or row["state"] != stage:
                return None
            permit = _permit(row)
            decision = recheck(permit.scope, **current)
            if decision.status == "pending":
                self._event(db, ticket, "evidence_missing", actor, decision.reasons)
                return None
            if decision.status == "continue":
                state = "approved" if stage == "requested" else "pending"
            else:
                state = "stale" if decision.status == "reconfirm" else "stopped"
            operator = actor if state == "approved" else row["operator"]
            if state == "pending":
                closed = self._closed(db, permit.parent)
                if closed and destination != closed["destination"]:
                    self._event(db, ticket, "destination_mismatch", actor)
                    return None
                if destination is not None:
                    db.execute("UPDATE approvals SET destination=? WHERE ticket=?",
                               (_label(destination), ticket))
            db.execute("UPDATE approvals SET state=?,operator=? WHERE ticket=?", (state, operator, ticket))
            self._event(db, ticket, state, actor, decision.reasons)
            return permit if decision.status == "continue" else None

    def confirm(self, ticket, operator, current):
        """Only the trusted review surface calls this after an explicit human decision."""
        return self._advance(ticket, "requested", operator, current) is not None

    def stop(self, ticket, operator):
        with self._transaction() as db:
            if db.execute("""UPDATE approvals SET state='stopped' WHERE ticket=?
                             AND state IN ('requested','approved')""", (ticket,)).rowcount != 1:
                return False
            self._event(db, ticket, "stopped", operator)
            return True

    def claim(self, ticket, current, *, destination=None):
        """Bind an optional exclusive endpoint before issuing a single permit."""
        return self._advance(ticket, "approved", "host", current, destination)

    def withdraw_pending(self, ticket, operator, destination, cancel):
        """Host-only, explicit withdrawal. A request for cancellation is not proof.

        Call only a trusted, idempotent cancellation adapter for the enrolled
        endpoint. The caller must still reconcile a started or completed job.
        A crash between the two writes is recovered by querying that endpoint.
        """
        _label(destination)
        with self._transaction() as db:
            row = self._row(db, ticket)
            if (not row or row["state"] != "pending" or row["destination"] != destination):
                return False
            self._event(db, ticket, "withdraw_requested", operator)
        # The receiver serializes cancellation against admission and execution.
        # Never hold the host ledger while waiting on an independent receiver.
        return self.close_unexecuted(ticket, cancel)

    def close_unexecuted(self, ticket, verify):
        """Resolve a pending attempt without issuing another permit.

        The host selects a trusted verifier for the enrolled destination. It must
        read a unique, conflict-free terminal record that also prevents late use.
        Never expose this operation or proof construction to an agent.
        """
        with self._transaction(read=True) as db:
            row = self._row(db, ticket)
            if (not row or row["state"] != "pending" or not row["destination"]):
                return False
            permit, destination = _permit(row), row["destination"]
        try:
            proof = verify(permit, destination)
        except (OSError, sqlite3.Error, ValueError):
            return False
        if (not isinstance(proof, NonExecution) or proof.final is not True or proof.fenced is not True
                or proof.permit != permit or proof.destination != destination
                or proof.reason not in ("rejected", "cancelled")
                or type(proof.reference) is not str or not proof.reference.strip()):
            return False
        with self._transaction() as db:
            if db.execute("""UPDATE OR IGNORE approvals SET state='not_applied',receipt=?
                             WHERE ticket=? AND state='pending' AND destination=?""",
                          (proof.reference, ticket, destination)).rowcount != 1:
                return False
            self._event(db, ticket, "not_applied", "verifier", (proof.reason,))
            return True

    def reconcile(self, ticket, verify):
        """No retry even if a verifier times out or a process died just before dispatch."""
        with self._transaction(read=True) as db:
            row = self._row(db, ticket)
            if not row or row["state"] != "pending":
                return False
            permit = _permit(row)
        try:
            proof = verify(permit)
        except (OSError, sqlite3.Error, ValueError):
            proof = None
        scope = permit.scope
        if (not isinstance(proof, Verified) or type(proof.reference) is not str
                or not proof.reference.strip() or (proof.ticket, proof.action, proof.target, proof.revision)
                != (ticket, scope.action, scope.target, scope.revision)):
            return False
        with self._transaction() as db:
            if db.execute("""UPDATE OR IGNORE approvals SET state='confirmed',receipt=?
                             WHERE ticket=? AND state='pending'""", (proof.reference, ticket)).rowcount != 1:
                return False
            self._event(db, ticket, "confirmed", "verifier")
            return True

    def summary(self):
        """One entry per business case. Earlier stale decisions stay in the history."""
        with self._transaction(read=True) as db:
            rows = db.execute("""SELECT a.state, t.event, count(*) FROM approvals a
                JOIN timeline t ON t.seq=(SELECT max(seq) FROM timeline WHERE ticket=a.ticket)
                WHERE a.seq IN (SELECT max(seq) FROM approvals GROUP BY parent)
                GROUP BY a.state,t.event""")
            cases = {}
            for state, event, count in rows:
                key = "needs_evidence" if event == "evidence_missing" else state
                cases[key] = cases.get(key, 0) + count
            total = db.execute("SELECT count(*) FROM approvals").fetchone()[0]
            return dict(cases=sum(cases.values()), tickets=total, latest=cases)

    def inspect(self, ticket):
        """Status and audit only. No effect, ticket secrets, receipt values or raw scope facts."""
        with self._transaction(read=True) as db:
            row = self._row(db, ticket)
            if not row:
                raise ValueError("unknown follow-on ticket")
            events = db.execute("""SELECT event,actor,at_ns,detail FROM timeline
                                   WHERE ticket=? ORDER BY seq""", (ticket,)).fetchall()
            latest = db.execute("SELECT 1 FROM approvals WHERE parent=? AND seq>? LIMIT 1",
                                (row["parent"], row["seq"])).fetchone() is None
            enrolled = bool(row["destination"])
            step = {"requested": "human_review", "approved": "recheck_before_claim",
                    "pending": "verify_with_endpoint" if enrolled else "verify_effect_only",
                    "not_applied": "request_new_approval", "stale": "review_changed_scope",
                    "stopped": "remain_stopped", "confirmed": "complete"}[row["state"]]
            if not latest:
                step = "check_successor"
            elif row["state"] == "pending" and events[-1]["event"] == "withdraw_requested":
                step = "verify_withdrawal_or_effect"
            elif events[-1]["event"] in ("evidence_missing", "destination_mismatch"):
                step = events[-1]["event"]
            scope = _permit(row).scope
            return dict(state=row["state"], action=scope.action, revision=scope.revision,
                        latest=latest, next_step=step,
                        operator=row["operator"], has_receipt=row["receipt"] is not None,
                        events=[dict(event=e, actor=a, at_ns=t, reasons=json.loads(d))
                                for e, a, t, d in events])


@dataclass(frozen=True)
class Delivery:
    """Opaque to the agent. Carried only by the trusted worker transport."""
    destination: str
    permit: Permit


def _binding(permit):
    data = json.dumps([permit.ticket, permit.parent, _scope_data(permit.scope)])
    return sha256(data.encode()).hexdigest()


class ExecutionInbox:
    """One exclusive destination. Never reopen a missing file by creating it."""

    @classmethod
    def create(cls, path, *, allow_early=False):
        if type(allow_early) is not bool:
            raise ValueError("early withdrawal must be explicitly enabled")
        path = Path(path).resolve()
        os.close(os.open(path, os.O_EXCL | os.O_CREAT | os.O_WRONLY, 0o600))
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE identity(origin TEXT PRIMARY KEY, early INTEGER NOT NULL)")
            db.execute("INSERT INTO identity VALUES(?,?)", ("inbox-"+uuid.uuid4().hex, int(allow_early)))
            db.execute("""CREATE TABLE entries(
                ticket TEXT PRIMARY KEY, binding TEXT NOT NULL,
                state TEXT NOT NULL CHECK(state IN ('ready','blocked','started','cancelled')),
                receipt TEXT UNIQUE, CHECK((state='cancelled')=(receipt IS NOT NULL)))""")
            db.execute("""CREATE TABLE transitions(
                seq INTEGER PRIMARY KEY, ticket TEXT NOT NULL, event TEXT NOT NULL,
                UNIQUE(ticket,event))""")
        return cls(path)

    def __init__(self, path):
        self.path = Path(path).resolve()
        with self._transaction(read=True) as db:
            self._identity, = db.execute("SELECT origin,early FROM identity").fetchall()

    @property
    def destination(self):
        return self._identity[0]

    @contextmanager
    def _transaction(self, *, read=False):
        uri = self.path.as_uri() + ("?mode=ro" if read else "?mode=rw")
        with closing(sqlite3.connect(uri, uri=True, timeout=10, isolation_level=None)) as db, db:
            db.execute("BEGIN" if read else "BEGIN IMMEDIATE")
            if hasattr(self, "_identity"):
                if db.execute("SELECT origin,early FROM identity").fetchall() != [self._identity]:
                    raise ValueError("inbox changed")
            yield db

    def claim(self, store, ticket, current):
        """Return the only delivery envelope, without registering or starting it."""
        with self._transaction(read=True):
            pass
        p = store.claim(ticket, current, destination=self.destination)
        return Delivery(self.destination, p) if p is not None else None

    @staticmethod
    def _row(db, ticket):
        return db.execute("SELECT binding,state,receipt FROM entries WHERE ticket=?", (ticket,)).fetchone()

    @staticmethod
    def _events(db, ticket):
        return [e for e, in db.execute("SELECT event FROM transitions WHERE ticket=? ORDER BY seq", (ticket,))]

    @staticmethod
    def _event(db, ticket, event):
        db.execute("INSERT INTO transitions(ticket,event) VALUES(?,?)", (ticket, event))

    def _matches(self, delivery):
        return isinstance(delivery, Delivery) and delivery.destination == self.destination

    def status(self, permit):
        """Read-only receiver state for a trusted host. Never authorizes execution."""
        with self._transaction(read=True) as db:
            row = self._row(db, permit.ticket)
            history = self._events(db, permit.ticket)
            if not row:
                return "unknown" if history else "absent"
            if row[0] != _binding(permit):
                return "unknown"
            allowed = {
                "ready": (["ready"],),
                "started": (["ready","started"],),
                "blocked": (["ready","stopped"], ["ready","reconfirm"]),
                "cancelled": (["cancelled"], ["ready","cancelled"],
                              ["ready","stopped","cancelled"], ["ready","reconfirm","cancelled"]),
            }
            return row[1] if history in allowed.get(row[1], ()) else "unknown"

    def register(self, delivery):
        """No upsert. A cancellation arriving first permanently occupies the key."""
        if not self._matches(delivery):
            return False
        p = delivery.permit
        with self._transaction() as db:
            if self._row(db, p.ticket) or self._events(db, p.ticket):
                return False
            db.execute("INSERT INTO entries VALUES(?,?,'ready',NULL)", (p.ticket, _binding(p)))
            self._event(db, p.ticket, "ready")
            return True

    def start(self, delivery, current):
        """Consume once before any side effect. A started ticket is never recycled."""
        if not self._matches(delivery):
            return False
        p = delivery.permit
        with self._transaction() as db:
            if (self._row(db, p.ticket) != (_binding(p), "ready", None)
                    or self._events(db, p.ticket) != ["ready"]):
                return False
            status = recheck(p.scope, **current).status
            if status != "continue":
                # Lost evidence may return. A known revocation or drift cannot be
                # erased by presenting a later matching snapshot of the old scope.
                if status in ("stopped", "reconfirm"):
                    db.execute("UPDATE entries SET state='blocked' WHERE ticket=?", (p.ticket,))
                    self._event(db, p.ticket, status)
                return False
            db.execute("UPDATE entries SET state='started' WHERE ticket=?", (p.ticket,))
            self._event(db, p.ticket, "started")
            return True

    def withdraw(self, store, ticket, operator):
        """Call only after an authorized operator requests cancellation."""
        return store.withdraw_pending(ticket, operator, self.destination, self._cancel)

    def _cancel(self, p, destination):
        if destination != self.destination:
            return None
        with self._transaction() as db:
            row = self._row(db, p.ticket)
            events = self._events(db, p.ticket)
            binding = _binding(p)
            if row is None and not events and self._identity[1] == 1:
                db.execute("INSERT INTO entries VALUES(?,?,'cancelled',?)",
                           (p.ticket, binding, uuid.uuid4().hex))
                self._event(db, p.ticket, "cancelled")
            elif ((row == (binding, "ready", None) and events == ["ready"])
                  or (row == (binding, "blocked", None)
                      and events in (["ready","stopped"], ["ready","reconfirm"]))):
                db.execute("UPDATE entries SET state='cancelled',receipt=? WHERE ticket=?",
                           (uuid.uuid4().hex, p.ticket))
                self._event(db, p.ticket, "cancelled")
        # Only attest a committed decision. After an interruption verify() is read-only.
        return self.verify(p, destination)

    def verify(self, p, destination):
        """Trusted adapter for Continuations.close_unexecuted. Never creates a record."""
        if destination != self.destination:
            return None
        with self._transaction(read=True) as db:
            row = self._row(db, p.ticket)
            if (not row or row[:2] != (_binding(p), "cancelled") or not row[2]
                    or self._events(db, p.ticket) not in (["cancelled"], ["ready","cancelled"],
                        ["ready","stopped","cancelled"], ["ready","reconfirm","cancelled"])):
                return None
            return NonExecution(p, destination, row[2], "cancelled", final=True, fenced=True)
