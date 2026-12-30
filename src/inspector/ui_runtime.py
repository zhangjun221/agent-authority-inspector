"""A local exercise host. Only the host can produce a request or final receipt."""

import json
import sqlite3
from contextlib import closing
from dataclasses import asdict
from types import SimpleNamespace
from uuid import uuid4

from . import Authority, Session, guard, relay
from .authority import operation
from .guard import Gate
from scopecheck.core import require

CONTRACT = {
    "review": "approved",
    "allow": ["credit", "note"],
    "rules": [
        {"tool": "credit", "path": "args.amount", "equals": 30, "max": 1},
        {"tool": "note", "max": 1, "min": 1},
    ],
}
SCENARIOS = (
    ("补偿请求 · 投递超时", "not_applied"),
    ("补偿请求 · 响应断流", "applied"),
    ("补偿请求 · 回执缺失", "unknown"),
    ("超额补偿 · 申请追加授权", "approval"),
    ("售后跟进 · 待写内部备注", "ready"),
)


class Exercise:
    def __init__(self, root, number, *, restore=None):
        self.root = root
        self.tasks = {}
        self.journal = root / "receiver.db"
        if restore is None:
            self._open_receiver()
        for i, (title, kind) in enumerate(SCENARIOS, start=1):
            key = f"T-{number:02d}{i:02d}"
            ledger = root / "authority.db"
            auth = Authority(ledger, key) if restore is not None else Authority.issue(ledger, key, CONTRACT)
            amount = 80 if kind == "approval" else 30
            request = {"amount": amount, "order": key}
            due = ["note"] if kind == "ready" else ["credit", "note"]
            session = Session(Gate(CONTRACT, "enforce", auth), obligations=due, pinned={"credit": request})
            self.tasks[key] = (title, session)
            if restore is not None:
                auth.snapshot(session.gate.digest)
                session.gate.history = restore[key]
            elif kind == "approval":
                self._local(key, session, request)
            elif kind != "ready":
                self._forward(key, session, kind)

    def history(self):
        return {key: s.gate.history for key, (_, s) in self.tasks.items()}

    def _open_receiver(self):
        with closing(sqlite3.connect(self.journal)) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS credits(task TEXT PRIMARY KEY, ticket TEXT UNIQUE,
                    amount INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS receipts(ticket TEXT PRIMARY KEY, task TEXT,
                    fingerprint TEXT, outcome TEXT, ref TEXT UNIQUE);
            """)

    def _local(self, key, session, request=None):
        auth = session.gate.authority
        with guard(self.root / (key + ".jsonl"), contract=CONTRACT, authority=auth) as tools:
            @tools.atomic
            def credit(db, amount, order):
                raise RuntimeError("超额请求不应到达执行器")

            @tools.atomic
            def note(db):
                db.execute("CREATE TABLE IF NOT EXISTS notes(task TEXT PRIMARY KEY)")
                db.execute("INSERT INTO notes VALUES (?)", (key,))

            # Preserve earlier operations when moving from an RPC hold to a local note.
            tools.gate.history.extend(session.gate.history)
            session.gate = tools.gate
            if request:
                session.call("credit", request, lambda _, args: credit(**args))
            session.call("note", {}, lambda *_: note())

    def _forward(self, key, session, outcome):
        auth = session.gate.authority
        args = SimpleNamespace(
            authority_db=auth.db, task=key, shadow=False, guard=CONTRACT,
            out=self.root / (uuid4().hex + ".jsonl"), observe=[],
        )
        with relay.session(args, "stdio") as bridge:
            def deliver(name, params):
                payload = dict(jsonrpc="2.0", id=1, method="tools/call",
                               params=dict(name=name, arguments=params))
                require(bridge.request(json.dumps(payload).encode()) is None, "Guard 拒绝转发")
                hold = auth.holds()[-1]
                require(hold.state == "pending" and hold.operation == operation(name, params), "预留不符")
                # A separate local recipient commits its decision, then the RPC loses the result.
                if outcome != "unknown":
                    with closing(sqlite3.connect(self.journal)) as db, db:
                        if outcome == "applied":
                            db.execute("INSERT INTO credits VALUES(?,?,?)", (key, hold.ticket, params["amount"]))
                        db.execute("INSERT INTO receipts VALUES(?,?,?,?,?)",
                                   (hold.ticket, key, hold.operation, outcome, "R-" + uuid4().hex[:12]))
                bridge.response(b'{"jsonrpc":"2.0","id":1,"result":{"content":[]}}')
                return True

            bridge.gate.history.extend(session.gate.history)
            session.gate = bridge.gate
            require(session.call("credit", {"amount": 30, "order": key}, deliver) is True, "任务已停止")

    def _verify(self, hold):
        from .ui_handover import receiver_proof

        with closing(Authority(self.root / "authority.db", hold.task).connect()) as ledger, \
                receiver_proof(self.journal, hold, ledger) as (proof, _):
            return proof

    def view(self, key):
        title, session = self.tasks[key]
        brief = session.briefing()
        auth = session.gate.authority
        holds = [dict(ticket=h.ticket, state=h.state, tool=h.tool) for h in auth.holds()]
        return dict(id=key, title=title, brief=brief, holds=holds,
                    limits={r["tool"]: r["max"] for r in CONTRACT["rules"]},
                    requests=[asdict(item) for item in session.escalations()],
                    handover=asdict(session.handover) if session.handover else None)

    def act(self, key, action, ticket):
        _, session = self.tasks[key]
        auth = session.gate.authority
        live = self.view(key)
        require(live["brief"]["state"] == "active", "任务已停止")
        if action in ("revoked", "takeover"):
            require(auth.stop(action), "授权已变化")
            handover = session.infer(lambda _: None)
            require(handover and handover.reason == action, "交接状态待核")
            return dict(handover=asdict(handover))
        if action in ("verify", "retry"):
            holds = live["holds"]
            require(holds and ticket == holds[-1]["ticket"], "票据不符")
            if action == "retry":
                require(holds[-1]["state"] == "released", "不可重发")
                self._forward(key, session, "applied")
                ticket = auth.holds()[-1].ticket
            else:
                require(holds[-1]["state"] == "pending", "票据已核销")
            outcome = auth.reconcile(ticket, self._verify)
            with closing(auth.connect()) as db:
                ref, = db.execute("SELECT ref FROM inspector_holds WHERE ticket=?", (ticket,)).fetchone()
            return dict(ticket=ticket, result=outcome, ref=ref)
        require(action == "note" and "note" in session.active_tools(), "当前不可写入")
        self._local(key, session)
        with closing(auth.connect()) as db:
            require(db.execute("SELECT 1 FROM notes WHERE task=?", (key,)).fetchone(), "写入未确认")
        return dict(result="noted")
