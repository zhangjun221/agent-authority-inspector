"""Task-scoped telemetry and human settlement. No raw model, tool or policy payloads."""

import json
import sqlite3
import time
from contextlib import closing
from dataclasses import asdict
from pathlib import Path
from threading import RLock

from scopecheck.core import require
from .authority import Authority, Receipt
from .ui_handover import label, reference


def _event(db, auth, kind, actor, **details):
    db.execute("INSERT INTO inspector_log(task,stamp,kind,actor,detail) VALUES(?,?,?,?,?)",
               (auth.task, time.time_ns(), kind, actor, json.dumps(details, allow_nan=False)))


class Monitor:
    """One trusted serial session. Several observers can read the same authority DB."""

    def __init__(self, session, framework):
        self.session = session
        self.auth = session.gate.authority
        label(self.auth.task)
        with self.auth.transaction() as db:
            self.auth.read(db, session.gate.digest)
            db.execute("""CREATE TABLE IF NOT EXISTS inspector_log(
                seq INTEGER PRIMARY KEY, task TEXT NOT NULL, stamp INTEGER NOT NULL,
                kind TEXT NOT NULL, actor TEXT NOT NULL, detail TEXT NOT NULL)""")
            _event(db, self.auth, "connected", "host", framework=framework)

    def emit(self, kind, **detail):
        s = self.session
        brief = s.briefing()
        with self.auth.transaction() as db:
            _event(db, self.auth, kind, "host", **detail, brief=brief,
                   requests=[asdict(x) for x in s.escalations()],
                   handover=asdict(s.handover) if s.handover else None)

    def call(self, call):
        note, ev = call["note"], call["event"]
        self.emit("tool", tool=ev["name"], line=ev["request"], decision=note["decision"],
                  action=note["action"], reasons=note["reasons"], ticket=note.get("ticket"))


def publish_receipt(path, hold, receipt):
    """Trusted recipient/verifier only. Never call this from an agent or browser."""
    require(isinstance(receipt, Receipt) and receipt.ticket == hold.ticket and
            receipt.complete is True and receipt.final is True and
            receipt.outcome in ("applied", "not_applied"), "需要绑定原票据的完整最终回执")
    reference(receipt.ref)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS inspector_receipts(
            ticket TEXT NOT NULL, task TEXT NOT NULL, operation TEXT NOT NULL,
            outcome TEXT NOT NULL, reference TEXT NOT NULL)""")
        db.execute("INSERT INTO inspector_receipts VALUES(?,?,?,?,?)",
                   (hold.ticket, hold.task, hold.operation, receipt.outcome, receipt.ref))


class LiveConsole:
    """Bind exactly one pre-issued task. No paths or conclusions supplied by the browser."""

    def __init__(self, path, task, operator, receipts=None):
        self.auth = Authority(path, label(task))
        self.operator = label(operator)
        self.receipts = Path(receipts).absolute() if receipts else None
        self.lock = RLock()
        with closing(self.auth.connect()) as db:
            row = db.execute("SELECT contract FROM inspector_authority WHERE task=?", (task,)).fetchone()
            require(row and db.execute("SELECT 1 FROM inspector_log WHERE task=?", (task,)).fetchone(),
                    "请先启动该任务的适配器或 MCP --live")
            self.digest = row[0]
            self.auth.read(db, self.digest)

    def _events(self, db):
        return [dict(seq=i, time=t, kind=k, actor=a, **json.loads(d))
                for i,t,k,a,d in db.execute(
                    "SELECT * FROM (SELECT seq,stamp,kind,actor,detail FROM inspector_log "
                    "WHERE task=? ORDER BY seq DESC LIMIT 100) ORDER BY seq", (self.auth.task,))]

    def state(self):
        with closing(self.auth.connect()) as db:
            db.execute("BEGIN")
            state, used, at = self.auth.read(db, self.digest)
            events = self._events(db)
            holds = [dict(ticket=h.ticket, tool=h.tool, state=h.state) for h in self.auth._holds(db)]
            return dict(live=True, task=self.auth.task, operator=self.operator, status=state,
                        used=used, changed=at, revision=events[-1]["seq"], events=events, holds=holds,
                        verifier=self.receipts is not None)

    def _proof(self, db, hold):
        if (not self.receipts or self.receipts.is_symlink() or not self.receipts.is_file()
                or self.receipts.samefile(self.auth.db)):
            return None
        # Keep the verifier's read transaction open until the local decision commits.
        db.execute("ATTACH DATABASE ? AS recipient", (self.receipts.as_uri() + "?mode=ro",))
        db.execute("PRAGMA trusted_schema=OFF")
        if db.execute("PRAGMA recipient.journal_mode").fetchone()[0] != "delete":
            return None
        rows = db.execute("SELECT task,operation,outcome,reference FROM recipient.inspector_receipts "
                          "WHERE ticket=?", (hold.ticket,)).fetchall()
        if len(rows) != 1:
            return None
        task, op, outcome, ref = rows[0]
        if ((task, op) != (hold.task, hold.operation) or outcome not in ("applied", "not_applied")
                or db.execute("SELECT count(*) FROM recipient.inspector_receipts "
                              "WHERE reference=?", (ref,)).fetchone()[0] != 1):
            return None
        return Receipt(hold.ticket, outcome, reference(ref), True, True)

    def dispatch(self, cmd):
        auth = self.auth
        require(isinstance(cmd, dict) and set(cmd)=={"action", "target", "ticket", "revision"}
                and cmd["target"] == auth.task, "任务不匹配")
        action, ticket = cmd["action"], cmd["ticket"]
        with self.lock, auth.transaction() as db:
            state, _, at = auth.read(db, self.digest)
            events = self._events(db)
            if action in ("takeover", "revoked"):
                # A new telemetry event must not prevent stopping this same non-reissuable task.
                require(state == "active" and ticket == "", "任务已停止")
                db.execute("UPDATE inspector_authority SET state=?,changed_ns=? WHERE task=?",
                           (action, time.time_ns(), auth.task))
                _event(db, auth, action, self.operator)
                return {"result": action}
            require(state in ("revoked", "takeover") and action in ("inspect", "close")
                    and cmd["revision"] == events[-1]["seq"], "请先停止并刷新")
            hold = next((h for h in auth._holds(db) if h.ticket == ticket and h.state == "pending"), None)
            require(hold, "票据不符或已结案")
            proof = self._proof(db, hold)
            if not proof:
                outcome, ref, result = None, None, "pending"
            else:
                outcome, ref, result = proof.outcome, proof.ref, "verified"
                if action == "close":
                    last = next((e for e in reversed(events) if e.get("ticket")==ticket
                                 and e["kind"]=="inspect"), {})
                    if last.get("result") == "verified" and (
                        last.get("outcome"), last.get("ref"), last.get("actor")
                    ) == (outcome, ref, self.operator):
                        result = auth.finalize_stopped(db, self.digest, at, hold.operation, proof)
                    else:
                        result = "pending"
            _event(db, auth, "close" if result in ("consumed","closed_unapplied") else "inspect",
                   self.operator, result=result, ticket=ticket, outcome=outcome, ref=ref)
            return {"result": result}
