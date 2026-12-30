"""Human-only follow-up. The browser supplies an optional locator, never a payment result."""

import json
import os
import re
import sqlite3
import stat
from contextlib import closing, contextmanager

from scopecheck.core import require
from scopecheck.wire import unique

from .authority import Authority, Receipt, operation
from .projection import load

MAX_BYTES = 12 * 1024 * 1024
CREDENTIAL = re.compile(r"(?i)\bbearer\s+\S{6,}|\bsk-\S{12,}|-----BEGIN [^\n]*PRIVATE KEY-----")
LABEL = re.compile(r"[\w.:-]{1,100}")


def label(value):
    require(
        isinstance(value, str) and LABEL.fullmatch(value) and not CREDENTIAL.search(value),
        "请提供不含路径、凭证或个人资料的短标识",
    )
    return value


def read_bytes(path):
    require(not path.is_symlink() and path.is_file(), "输入须为普通文件")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(fd, "rb") as f:
        require(stat.S_ISREG(os.fstat(fd).st_mode), "输入须为普通文件")
        data = f.read(MAX_BYTES + 1)
    require(len(data) <= MAX_BYTES, "单个输入大于 12 MiB")
    return data


def invalid_number(_):
    raise ValueError("非有限数值")


def loads(raw):
    return json.loads(raw, object_pairs_hook=unique, parse_constant=invalid_number)


FOLLOWUP = ("claim", "attach", "inspect", "close")
STOPPED = ("revoked", "takeover")


def reference(value):
    require(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,63}", value)
            and not CREDENTIAL.search(value), "只填写脱敏回执编号")
    return value


def external_summary(spec):
    """Read the existing Session dataclass serialization. It has no authority in this console."""
    from pathlib import Path

    name, sep, path = spec.partition("=")
    require(sep, "交接单格式为 任务代号=文件")
    raw = loads(read_bytes(Path(path)))
    require(raw["reason"] in (*STOPPED, "unknown"), "不支持的交接状态")
    require(all(p.get("retry") is False for p in raw["pending"]), "未禁止重发的交接单不可导入")
    return dict(task=label(name), reason=raw["reason"],
                applied=[label(a["tool"]) for a in raw["applied"]],
                pending=[dict(tool=label(p["tool"]), ticket=reference(p["ticket"])) for p in raw["pending"]],
                transferred=[label(t) for t in raw["transferred_obligations"]])


def _check(db, hold, locator, released):
    if hold.tool != "credit" or hold.operation != operation("credit", {"amount": 30, "order": hold.task}):
        return None, "request"
    rows = db.execute("SELECT task,fingerprint,outcome,ref FROM receipts WHERE ticket=?",
                      (hold.ticket,)).fetchall()
    if not rows:
        return None, "missing"
    if len(rows) != 1:
        return None, "duplicate"
    task, fingerprint, outcome, ref = rows[0]
    if (task, fingerprint) != (hold.task, hold.operation):
        return None, "request"
    if outcome not in ("applied", "not_applied"):
        return None, "incomplete"
    try:
        reference(ref)
    except ValueError:
        return None, "incomplete"
    if locator and locator != ref:
        return None, "locator"
    if db.execute("SELECT count(*) FROM receipts WHERE ref=?", (ref,)).fetchone()[0] != 1:
        return None, "duplicate"
    # One compensation per demo task. A prior independently released attempt can coexist
    # with its same-request retry. A second, unrelated receipt cannot.
    others = db.execute("SELECT ticket,fingerprint,outcome,ref FROM receipts WHERE task=? AND ticket<>?",
                        (hold.task, hold.ticket)).fetchall()
    if sorted(others) != sorted(released):
        return None, "duplicate"
    actual = db.execute("SELECT task,ticket,amount FROM credits WHERE task=? OR ticket=?",
                        (hold.task, hold.ticket)).fetchall()
    expected = [(hold.task, hold.ticket, 30)] if outcome == "applied" else []
    if actual != expected:
        return None, "conflict"
    return Receipt(hold.ticket, outcome, ref, complete=True, final=True), None


@contextmanager
def receiver_proof(path, hold, ledger, locator=""):
    # Keep the receiver's read transaction until the host finishes its decision.
    db = None
    try:
        try:
            if path.is_symlink():
                raise ValueError("接收库不可用")
            db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("BEGIN")
            released = ledger.execute(
                "SELECT ticket,operation,'not_applied',ref FROM inspector_holds "
                "WHERE task=? AND state='released' AND fence=0", (hold.task,),
            ).fetchall()
            proof = _check(db, hold, locator, released)
        except (OSError, sqlite3.Error, ValueError):
            proof = None, "unavailable"
        yield proof
    finally:
        if db is not None:
            db.close()


def cases(events):
    """Project the immutable stop record plus later decisions; never rewrite the original handover."""
    queue = {}
    for e in reversed(events):
        if e["action"] in STOPPED:
            for item in e["handover"]["pending"]:
                ticket = item["ticket"]
                queue[ticket] = dict(task=e["target"], ticket=ticket, tool=item["tool"], batch=e["batch"],
                                     stop=e["action"], opened=e["seq"], owner=e["actor"], locator="",
                                     phase="pending", reason="unchecked", outcome=None, ref=None,
                                     updated=e["time"], verified=None)
        elif e["action"] in FOLLOWUP:
            row = queue[e["ticket"]]
            row.update(updated=e["time"], owner=e["actor"])
            if e["action"] == "attach":
                row.update(locator=e["locator"], phase="pending", reason="unchecked")
            elif e["action"] in ("inspect", "close"):
                row.update(phase=e["phase"], reason=e.get("reason"))
                if e["phase"] == "verified":
                    row.update(outcome=e["outcome"], ref=e["ref"], verified=e["seq"])
                if e["phase"] == "closed":
                    row.update(closed=e["seq"], settlement=e["settlement"])
    return queue


def follow_up(console, command, contract):
    """Serialize closure with the local hold and the audit insert in one SQLite transaction."""
    action, key, ticket = (command[k] for k in ("action", "target", "ticket"))
    row = cases(console.events).get(ticket)
    require(row and row["task"] == key and row["phase"] != "closed", "交接项已关闭或不匹配")
    link = row["opened"]
    original = console.events[console.revision - link]
    require(original["seq"] == link and original["target"] == key, "交接单不一致")
    if action == "claim":
        return console._append(action, key, ticket=ticket, opened=link)
    require(row["owner"] == console.operator, "请先认领此项")
    if action == "attach":
        locator = command.get("ref")
        if locator != "":
            reference(locator)
        require(locator != row["locator"], "回执线索未变化")
        return console._append(action, key, ticket=ticket, opened=link, locator=locator)
    require(action == "inspect" or action == "close" and row["phase"] == "verified", "请先完成核验")
    auth = Authority(console.root / "authority.db", key)
    digest = load(contract)[2]
    stopped_ns = original["handover"]["effective_ns"]
    with closing(auth.connect()) as db:
        # Workspace databases use SQLite rollback journals on the same local filesystem.
        db.execute("ATTACH DATABASE ? AS activity", (console.audit.as_uri() + "?mode=rw",))
        require(all(db.execute(f"PRAGMA {schema}.journal_mode").fetchone()[0] == "delete"
                    for schema in ("main", "activity")), "只支持本机默认回滚日志")
        db.execute("BEGIN IMMEDIATE")
        state, _, changed = auth.read(db, digest)
        require(state == row["stop"] and changed == stopped_ns, "任务状态或交接时点已变化")
        hold = next((h for h in auth._holds(db) if h.ticket == ticket), None)
        require(hold and hold.state == "pending" and hold.tool == row["tool"], "票据不再待核")
        context = dict(ticket=ticket, opened=link, operation=hold.operation, locator=row["locator"])
        with receiver_proof(console.exercise.journal, hold, db, row["locator"]) as (proof, reason):
            if proof and row["verified"] and (proof.outcome, proof.ref) != (row["outcome"], row["ref"]):
                proof, reason = None, "changed"
            if not proof:
                event = console._event("inspect", key, **context, phase="pending", reason=reason,
                                       attempted=action)
            elif action == "inspect":
                event = console._event(action, key, **context, phase="verified",
                                       outcome=proof.outcome, ref=proof.ref)
            else:
                final = auth.finalize_stopped(db, digest, stopped_ns, hold.operation, proof)
                event = console._event(action, key, **context, phase="closed", outcome=proof.outcome,
                                       ref=proof.ref, verified=row["verified"], settlement=final)
            console._insert(db, event, attached=True)
            db.commit()
    return console._remember(event)
