"""Optional local authority bound to one task and one reviewed contract."""

import hashlib
import json
import uuid
from dataclasses import dataclass
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path

from scopecheck.core import require

from .projection import load
from . import delegation


@dataclass(frozen=True)
class Hold:
    ticket: str
    task: str
    tool: str
    operation: str
    keyed: bool
    state: str
    created_ns: int


@dataclass(frozen=True)
class Receipt:
    """Produced by a trusted verifier, never from model arguments or a tool error."""

    ticket: str
    outcome: str
    ref: str
    complete: bool = False
    final: bool = False


def operation(tool, args):
    encoded = json.dumps([tool, args], sort_keys=True, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def _schema(db):
    delegation.schema(db)
    db.execute("""CREATE TABLE IF NOT EXISTS inspector_holds(
        ticket TEXT PRIMARY KEY, task TEXT NOT NULL, contract TEXT NOT NULL, tool TEXT NOT NULL,
        operation TEXT NOT NULL, keyed INTEGER NOT NULL, units TEXT NOT NULL, state TEXT NOT NULL,
        fence INTEGER NOT NULL, created_ns INTEGER NOT NULL, settled_ns INTEGER, ref TEXT)""")


class Authority:
    """Share one issued task across processes. Only trusted application code may issue or stop it."""

    def __init__(self, db, task):
        require(isinstance(task, str) and bool(task.strip()), "需要真实任务标识")
        self.db = Path(db).resolve()
        self.task = task

    @classmethod
    def issue(cls, db, task, contract):
        cfg, _, digest = load(contract)
        require(cfg.get("review") != "required", "待复核草案不可签发")
        ref = cls(db, task)
        with closing(sqlite3.connect(ref.db)) as conn, conn:
            _schema(conn)
            conn.execute("""CREATE TABLE IF NOT EXISTS inspector_authority(
                task TEXT PRIMARY KEY, contract TEXT NOT NULL, state TEXT NOT NULL,
                counts TEXT NOT NULL, changed_ns INTEGER NOT NULL)""")
            conn.execute(
                "INSERT INTO inspector_authority VALUES (?, ?, 'active', '{}', ?)",
                (task, digest, time.time_ns()),
            )
            conn.execute("INSERT INTO inspector_delegations VALUES (?,NULL,?,?,'{}')",
                         (task, task, json.dumps(delegation.describe(cfg))))
        return ref

    @classmethod
    def delegate(cls, parent_db, parent_task, child_task, child_contract, *, parent_contract=None):
        """Trusted host only. Existing grants without a scope index need the original policy once."""
        parent, child = cls(parent_db, parent_task), cls(parent_db, child_task)
        cfg, _, digest = load(child_contract)
        require(cfg.get("review") != "required" and parent_task != child_task, "无效子委托")
        child_scope = delegation.describe(cfg)
        with parent.transaction() as db:
            row = db.execute("SELECT contract,state FROM inspector_authority WHERE task=?",
                             (parent_task,)).fetchone()
            require(row and row[1] == "active", "父授权不存在或已停止")
            _, root, scope, mapping = delegation.lookup(db, parent_task)
            if parent_contract is not None:
                original, _, expected = load(parent_contract)
                require(expected == row[0], "原合同不匹配")
                scope = delegation.describe(original)
                db.execute("INSERT OR IGNORE INTO inspector_delegations VALUES (?,NULL,?,?,'{}')",
                           (parent_task, parent_task, json.dumps(scope)))
            charges = delegation.prove(scope, child_scope, parent_task, mapping)
            db.execute("INSERT INTO inspector_authority VALUES (?,?,'active','{}',?)",
                       (child_task, digest, time.time_ns()))
            db.execute("INSERT INTO inspector_delegations VALUES (?,?,?,?,?)",
                       (child_task, parent_task, root, json.dumps(child_scope), json.dumps(charges)))
        return child

    @property
    def parent(self):
        with closing(self.connect()) as db:
            return delegation.lookup(db, self.task)[0]

    def connect(self):
        # Never create an empty replacement when the authority database goes away.
        return sqlite3.connect(self.db.as_uri() + "?mode=rw", uri=True, timeout=5, isolation_level=None)

    def stop(self, reason="revoked"):
        with self.transaction() as db:
            return bool(self._stop(db, reason))

    def _stop(self, db, reason):
        require(reason in ("revoked", "takeover"), "仅支持撤权或接管")
        at = time.time_ns()
        return [task for task, _ in delegation.subtree(db, self.task)
                if db.execute("UPDATE inspector_authority SET state=?,changed_ns=? "
                              "WHERE task=? AND state='active'", (reason, at, task)).rowcount]

    def read(self, conn, digest):
        row = conn.execute(
            "SELECT contract, state, counts, changed_ns FROM inspector_authority WHERE task=?", (self.task,)
        ).fetchone()
        if not row or row[0] != digest or row[1] not in ("active", "revoked", "takeover"):
            raise ValueError("invalid delegation")
        counts = json.loads(row[2])
        require(
            isinstance(counts, dict) and all(type(n) is int and n >= 0 for n in counts.values()),
            "额度账本损坏",
        )
        return row[1], counts, row[3]

    @contextmanager
    def transaction(self):
        with closing(self.connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                _schema(conn)  # G3 ledgers keep their original spent counts.
                yield conn
                if not conn.in_transaction:
                    raise RuntimeError("Guard 工具不得自行结束事务")
                conn.commit()
            finally:
                if conn.in_transaction:
                    conn.rollback()

    def spend(self, conn, digest, counts):
        _, before, _ = self.read(conn, digest)
        delegation.ancestors(conn, self.task, debit={k: v - before.get(k, 0) for k, v in counts.items()})
        changed = conn.execute(
            "UPDATE inspector_authority SET counts=? WHERE task=? AND contract=? AND state='active'",
            (json.dumps(counts, sort_keys=True), self.task, digest),
        ).rowcount
        require(changed == 1, "提交时授权已变化")

    def _holds(self, db):
        return [
            Hold(*r)
            for r in db.execute(
                """SELECT ticket,task,tool,operation,keyed,state,created_ns FROM inspector_holds
                   WHERE task=? ORDER BY created_ns,rowid""",
                (self.task,),
            )
        ]

    def holds(self):
        """List durable reservations for a trusted host, including terminal decisions."""
        with closing(self.connect()) as db:
            return self._holds(db)

    def snapshot(self, digest, *, session=False):
        """One read view. Never hold the transaction across tool or model calls."""
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            state, counts, at = self.read(db, digest)
            holds = self._holds(db)
            if not session:
                return state, counts, at, holds
            for key, used in delegation.ancestors(db, self.task).items():
                counts[key] = max(counts.get(key, 0), used)
            busy = {tool for task, tool, _, _ in delegation.shared_pending(db, self.task)
                    if task != self.task}
            return state, counts, at, holds, busy, delegation.lookup(db, self.task)[0]

    def barrier(self, db, event, proxy, claims):
        for owner, _, state, fingerprint in delegation.shared_pending(db, self.task, event["name"]):
            if state == "pending":
                return "pending"
            if (owner != self.task or not proxy or not claims
                    or fingerprint != operation(event["name"], event["args"])):
                return "same_key_only"
        return None

    def reserve(self, db, digest, event, keys):
        args = event["args"]
        key = args.get("idempotency_key")
        ticket = uuid.uuid4().hex
        fingerprint = operation(event["name"], args)
        db.execute(
            """UPDATE inspector_holds SET fence=0
                      WHERE task=? AND tool=? AND operation=? AND fence=1""",
            (self.task, event["name"], fingerprint),
        )
        db.execute(
            """INSERT INTO inspector_holds
            (ticket,task,contract,tool,operation,keyed,units,state,fence,created_ns)
            VALUES (?,?,?,?,?,?,?,'pending',0,?)""",
            (
                ticket,
                self.task,
                digest,
                event["name"],
                fingerprint,
                int(isinstance(key, str) and bool(key.strip())),
                json.dumps(keys),
                time.time_ns(),
            ),
        )
        return ticket

    def _settle(self, db, receipt):
        row = db.execute(
            """SELECT contract,units,state,keyed FROM inspector_holds
            WHERE task=? AND ticket=?""",
            (self.task, receipt.ticket),
        ).fetchone()
        require(row is not None, "未知预留")
        digest, units, state, keyed = row
        if state != "pending":
            return state
        active, counts, _ = self.read(db, digest)
        outcome = receipt.outcome
        replay = outcome == "replay_safe"
        if outcome == "applied":
            state = "consumed"
        elif outcome == "not_applied" or (replay and keyed):
            if active != "active":
                return "pending"
            for key in json.loads(units):
                require(counts.get(key, 0) > 0, "预留与计数不符")
                counts[key] -= 1
            self.spend(db, digest, counts)
            state = "released"
        else:
            return "pending"
        db.execute(
            """UPDATE inspector_holds SET state=?, fence=?, settled_ns=?, ref=?
                      WHERE ticket=? AND task=? AND state='pending'""",
            (state, int(replay), time.time_ns(), receipt.ref, receipt.ticket, self.task),
        )
        return state

    def finalize_stopped(self, db, digest, stopped_ns, fingerprint, proof):
        """Trusted human closeout inside the host's audit transaction. Never refund a unit."""
        require(db.in_transaction and isinstance(proof, Receipt)
                and proof.complete is True and proof.final is True
                and isinstance(proof.ref, str) and proof.ref.strip()
                and proof.outcome in ("applied", "not_applied"), "缺少可信最终回执")
        state, _, changed = self.read(db, digest)
        require(state in ("takeover", "revoked") and changed == stopped_ns, "交接时点不符")
        final = "consumed" if proof.outcome == "applied" else "closed_unapplied"
        changed = db.execute(
            """UPDATE inspector_holds SET state=?, settled_ns=?, ref=?
               WHERE task=? AND ticket=? AND contract=? AND operation=? AND state='pending'""",
            (final, time.time_ns(), proof.ref, self.task, proof.ticket, digest, fingerprint),
        ).rowcount
        require(changed == 1, "原票据不符或已结案")
        return final

    def reconcile(self, ticket, verify):
        """Only the trusted host invokes verify(Hold). Never hold a writer lock during I/O."""
        hold = next((h for h in self.holds() if h.ticket == ticket), None)
        require(hold is not None, "未知任务预留")
        if hold.state != "pending":
            return hold.state
        try:
            proof = verify(hold)
        except Exception:
            return "pending"
        if (
            not isinstance(proof, Receipt)
            or proof.ticket != ticket
            or proof.complete is not True
            or proof.final is not True
            or not isinstance(proof.ref, str)
            or not proof.ref.strip()
        ):
            return "pending"
        with self.transaction() as db:
            return self._settle(db, proof)
