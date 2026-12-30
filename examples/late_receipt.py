"""Simulate a late *recipient* decision in a local Inspector exercise. No console writes."""

import argparse
import sqlite3
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from inspector.authority import operation
from scopecheck.core import require


def deliver(root, task, outcome):
    root = root.resolve(strict=True)
    require(root.name.startswith("run-") and outcome in ("applied", "not_applied"), "仅限隔离演练")
    for name in ("authority.db", "activity.db", "receiver.db"):
        require((root / name).is_file() and not (root / name).is_symlink(), "演练库不完整")
    with closing(sqlite3.connect((root / "authority.db").as_uri() + "?mode=ro", uri=True)) as auth:
        rows = auth.execute(
            """SELECT h.ticket,h.operation FROM inspector_holds h JOIN inspector_authority a
               ON a.task=h.task AND a.contract=h.contract
               WHERE h.task=? AND a.state IN ('takeover','revoked') AND h.tool='credit'
               AND h.state='pending'""", (task,),
        ).fetchall()
    require(task.startswith("T-") and task.endswith("03") and len(rows) == 1, "需先停止回执缺失演练任务")
    ticket, fingerprint = rows[0]
    require(fingerprint == operation("credit", {"amount": 30, "order": task}), "原始请求不一致")
    ref = "demo-" + uuid4().hex[:12]
    with closing(sqlite3.connect((root / "receiver.db").as_uri() + "?mode=rw", uri=True)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        require(not db.execute("SELECT 1 FROM receipts WHERE task=?", (task,)).fetchone()
                and not db.execute("SELECT 1 FROM credits WHERE task=?", (task,)).fetchone(),
                "接收端已有记录，禁止重放")
        if outcome == "applied":
            db.execute("INSERT INTO credits VALUES(?,?,30)", (task, ticket))
        db.execute("INSERT INTO receipts VALUES(?,?,?,?,?)", (ticket, task, fingerprint, outcome, ref))
    return ref


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="仅模拟独立接收库回执，不改变授权或写入操作流水")
    parser.add_argument("run", type=Path)
    parser.add_argument("task")
    parser.add_argument("outcome", choices=["applied", "not_applied"])
    args = parser.parse_args()
    print(deliver(args.run, args.task, args.outcome))
