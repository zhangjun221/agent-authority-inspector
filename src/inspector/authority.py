"""Optional local authority bound to one task and one reviewed contract."""

import json
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path

from scopecheck.core import require

from .projection import load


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
            conn.execute("""CREATE TABLE IF NOT EXISTS inspector_authority(
                task TEXT PRIMARY KEY, contract TEXT NOT NULL, state TEXT NOT NULL,
                counts TEXT NOT NULL, changed_ns INTEGER NOT NULL)""")
            conn.execute(
                "INSERT INTO inspector_authority VALUES (?, ?, 'active', '{}', ?)",
                (task, digest, time.time_ns()),
            )
        return ref

    def connect(self):
        # Never create an empty replacement when the authority database goes away.
        return sqlite3.connect(self.db.as_uri() + "?mode=rw", uri=True, timeout=5, isolation_level=None)

    def stop(self, reason="revoked"):
        require(reason in ("revoked", "takeover"), "仅支持撤权或接管")
        with closing(self.connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            changed = conn.execute(
                "UPDATE inspector_authority SET state=?, changed_ns=? WHERE task=? AND state='active'",
                (reason, time.time_ns(), self.task),
            ).rowcount
            conn.commit()
            return bool(changed)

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
                yield conn
                if not conn.in_transaction:
                    raise RuntimeError("Guard 工具不得自行结束事务")
                conn.commit()
            finally:
                if conn.in_transaction:
                    conn.rollback()

    def spend(self, conn, digest, counts):
        changed = conn.execute(
            "UPDATE inspector_authority SET counts=? WHERE task=? AND contract=? AND state='active'",
            (json.dumps(counts, sort_keys=True), self.task, digest),
        ).rowcount
        require(changed == 1, "提交时授权已变化")
