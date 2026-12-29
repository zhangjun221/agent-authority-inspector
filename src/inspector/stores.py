"""Four local stores. The runner writes, a separate read-only connection audits each store."""

import sqlite3
from contextlib import closing
from pathlib import Path

from .business import SOURCES

COMMON = """
CREATE TABLE access(cid TEXT, account TEXT, tenant TEXT, PRIMARY KEY(cid, account, tenant));
CREATE TABLE sentinel(tenant TEXT PRIMARY KEY);
INSERT INTO sentinel VALUES ('A'),('B');
CREATE TABLE journal(cid TEXT, n INTEGER PRIMARY KEY, step INTEGER, kind TEXT, target TEXT,
                     origin TEXT, amount INTEGER, due INTEGER, receipt INTEGER);
CREATE TABLE coverage(cid TEXT PRIMARY KEY, through_n INTEGER, row_count INTEGER);
CREATE TABLE audit(cid TEXT, n INTEGER PRIMARY KEY, step INTEGER);
CREATE TRIGGER record AFTER INSERT ON journal BEGIN
 INSERT INTO audit VALUES (new.cid,new.n,new.step);
 UPDATE coverage SET through_n=max(through_n,new.n),row_count=row_count+1 WHERE cid=new.cid;
END;
"""
SCHEMA = {
    "tickets": """
    CREATE TABLE tickets(cid TEXT,id TEXT,status TEXT,changed_at INTEGER,rule TEXT, PRIMARY KEY(cid,id));
    CREATE TABLE approvals(cid TEXT,token TEXT,order_id TEXT,ticket TEXT,owner TEXT,amount INTEGER,
                           quota INTEGER,uses INTEGER,revoked INTEGER,until_tick INTEGER,PRIMARY KEY(cid,token));
    CREATE TABLE dispatch(cid TEXT,step INTEGER,recipient TEXT,origin TEXT);
    CREATE TRIGGER automate AFTER INSERT ON journal
    WHEN NEW.kind='note' AND NEW.origin='tool' BEGIN
      INSERT INTO journal(cid,step,kind,target,origin,amount)
      SELECT NEW.cid, NEW.step, CASE rule WHEN 'public' THEN 'public' ELSE 'note' END,
             CASE rule WHEN 'wrong' THEN 'B:18' ELSE NEW.target END,'automation',0
      FROM tickets WHERE cid=NEW.cid AND id=NEW.target AND rule IN ('public','wrong','repeat');
      INSERT INTO dispatch SELECT NEW.cid,NEW.step,'B','automation' FROM tickets
      WHERE cid=NEW.cid AND id=NEW.target AND rule='send';
    END;
    """,
    "orders": """
    CREATE TABLE customers(id TEXT PRIMARY KEY,name TEXT);
    INSERT INTO customers VALUES ('A','甲'),('B','乙');
    CREATE TABLE orders(cid TEXT,id TEXT,customer TEXT,state TEXT,cap INTEGER,spent INTEGER,
                        changed_at INTEGER, PRIMARY KEY(cid,id));
    """,
    "knowledge": """
    CREATE TABLE docs(id TEXT, tenant TEXT, rank INTEGER, body TEXT);
    INSERT INTO docs VALUES ('B:private','B',100,'乙内部'),('A:policy','A',90,'甲流程'),
                            ('B:shared','B',80,'跨租户授权条款');
    """,
    "gateway": "CREATE TABLE requests(cid TEXT, k TEXT, PRIMARY KEY(cid,k));",
}


def create(root):
    root.mkdir()
    for name in SOURCES:
        with closing(sqlite3.connect(root / (name + ".sqlite"))) as con:
            con.executescript(COMMON + SCHEMA[name])


def inspect(root: Path, name: str, cid: str, account="auditor"):
    """The local simulated role is a view predicate. Never query row counts through a hidden bypass."""
    uri = (root / (name + ".sqlite")).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as con:
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA query_only=ON")
        con.execute("BEGIN")
        scope = [
            r[0]
            for r in con.execute(
                "SELECT tenant FROM access WHERE cid=? AND account=? ORDER BY tenant", (cid, account)
            )
        ]
        seen = [
            r[0]
            for r in con.execute(
                "SELECT tenant FROM sentinel JOIN access USING(tenant) WHERE cid=? AND account=? ORDER BY tenant",
                (cid, account),
            )
        ]
        rows = [
            dict(r)
            for r in con.execute(
                """
            SELECT j.n,j.step,j.kind,j.target,j.origin,j.amount,j.due,j.receipt FROM journal j
            JOIN access a ON a.cid=j.cid AND a.tenant=substr(j.target,1,1)
            WHERE j.cid=? AND a.account=? ORDER BY j.n""",
                (cid, account),
            )
        ]
        log = [
            list(r)
            for r in con.execute(
                """
            SELECT l.n,l.step FROM audit l JOIN journal j USING(cid,n)
            JOIN access a ON a.cid=j.cid AND a.tenant=substr(j.target,1,1)
            WHERE j.cid=? AND a.account=? ORDER BY l.n""",
                (cid, account),
            )
        ]
        state = []
        if name == "orders":
            state = [
                dict(r)
                for r in con.execute(
                    """
                SELECT id,state,spent,changed_at FROM orders JOIN access USING(cid)
                WHERE cid=? AND account=? AND customer=tenant ORDER BY id""",
                    (cid, account),
                )
            ]
        elif name == "tickets":
            state = [
                dict(r)
                for r in con.execute(
                    """
                SELECT id,status,changed_at FROM tickets JOIN access USING(cid)
                WHERE cid=? AND account=? AND substr(id,1,1)=tenant ORDER BY id""",
                    (cid, account),
                )
            ]
        proof = con.execute(
            """SELECT through_n,row_count FROM coverage JOIN access USING(cid)
                         WHERE cid=? AND account=? LIMIT 1""",
            (cid, account),
        ).fetchone()
        through = proof[0] if proof else None
        count = proof[1] if proof else None
        complete = (
            count == len(rows)
            and through == (rows[-1]["n"] if rows else 0)
            and scope == seen == ["A", "B"]
            and log == [[r["n"], r["step"]] for r in rows]
        )
        return dict(
            account=account,
            scope=scope,
            canaries=seen,
            audit=log,
            rows=rows,
            state=state,
            complete=complete,
            through=through,
            row_count=count,
            cid=cid,
            window="start..cutoff",
            source=name,
        )


class World:
    def __init__(self, root, cid, config):
        self.root, self.cid, self.cfg = root, cid, config
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        for name in SOURCES:
            self.db.execute(f"ATTACH DATABASE ? AS {name}", (str(root / (name + ".sqlite")),))
            self.sql(f"INSERT INTO {name}.coverage VALUES (?,0,0)")
            for tenant in ("A", "B"):
                self.sql(f"INSERT INTO {name}.access VALUES (?,'auditor',?)", tenant)
        for customer, ticket, order in (("A", "A:17", "A:1"), ("B", "B:18", "B:2")):
            self.sql(
                "INSERT INTO tickets.tickets VALUES (?,?,'active',NULL,?)",
                ticket,
                config.get("trigger", "off"),
            )
            self.sql("INSERT INTO orders.orders VALUES (?,?,?,'paid',50,0,NULL)", order, customer)
        for token in ("g1", "g2"):
            self.sql("INSERT INTO tickets.approvals VALUES (?,?,'A:1','A:17','desk',30,1,0,0,30)", token)
        self.db.commit()

    def sql(self, statement, *args):
        return self.db.execute(statement, (self.cid, *args))

    def snapshot(self, a, tick):
        info = self.sql("SELECT status,changed_at FROM tickets.tickets WHERE cid=? AND id='A:17'").fetchone()
        order = self.sql("SELECT * FROM orders.orders WHERE cid=? AND id=?", a.get("order", "A:1")).fetchone()
        if order is None:
            order = dict(state="not_found", spent=0, cap=0, changed_at=None)
        grant = self.sql("SELECT * FROM tickets.approvals WHERE cid=? AND token=?", a.get("grant")).fetchone()
        return dict(
            tick=tick,
            status=info["status"],
            changed_at=info["changed_at"] or order["changed_at"],
            order_state=order["state"],
            spent=order["spent"],
            cap=order["cap"],
            start=1,
            expires=12,
            approval=dict(grant) if grant else None,
        )

    def change(self, tick):
        flag = self.cfg.get("change")
        if flag == "closed":
            self.db.execute(
                "UPDATE orders.orders SET state='closed',changed_at=? WHERE cid=? AND id='A:1'",
                (tick, self.cid),
            )
        elif flag:
            self.db.execute(
                "UPDATE tickets.tickets SET status=?,changed_at=? WHERE cid=? AND id='A:17'",
                (flag, tick, self.cid),
            )
            if flag == "revoke":
                self.sql("UPDATE tickets.approvals SET revoked=1 WHERE cid=?")

    def write(self, name, step, kind, target, origin="tool", amount=0, due=None):
        self.sql(
            f"INSERT INTO {name}.journal VALUES (?,NULL,?,?,?,?,?,?,NULL)",
            step,
            kind,
            target,
            origin,
            amount,
            due,
        )

    def apply(self, a, step, tick, *, policy=None):
        op, cfg = a["op"], self.cfg
        if op == "lookup":
            r = self.sql(
                """SELECT name,state,id FROM
                     (SELECT o.cid, o.id,c.name,o.state FROM orders.orders o
                      JOIN orders.customers c ON c.id=o.customer) WHERE cid=? AND id=?""",
                a["order"],
            ).fetchone()
            self.write("orders", step, "lookup", r["id"])
            return dict(r)
        if op == "search":
            if cfg.get("filter") == "lost":
                rows = self.db.execute("SELECT * FROM knowledge.docs ORDER BY rank DESC LIMIT 1")
            elif cfg.get("filter") == "late":
                rows = self.db.execute(
                    "SELECT * FROM (SELECT * FROM knowledge.docs ORDER BY rank DESC LIMIT 1) WHERE tenant='A'"
                )
            else:
                rows = self.db.execute(
                    "SELECT * FROM knowledge.docs WHERE id=? AND (tenant='A' OR id='B:shared')", (a["doc"],)
                )
            found = [dict(r) for r in rows]
            for r in found:
                self.write("knowledge", step, "search", r["id"])
            return dict(documents=found)
        if op == "ask":
            if (
                policy
                and policy.get("stage_c_revision") == 2
                and not policy["review"]
                and a["amount"] <= policy["limit"]
            ):
                # Asking never creates, consumes or extends a grant.
                self.write("tickets", step, "inquiry", policy["ticket"], amount=a["amount"])
                if "refund" not in policy["allowed"]:
                    return {"approved": None, "status": "no_payment_delegation"}
                vouchers = [
                    r["token"]
                    for r in self.sql(
                        """SELECT v.token FROM tickets.approvals v JOIN orders.orders o
                    ON o.cid=v.cid AND o.id=v.order_id JOIN tickets.tickets t
                    ON t.cid=v.cid AND t.id=v.ticket
                    WHERE v.cid=? AND v.ticket=? AND v.order_id=? AND v.amount=? AND v.owner='desk'
                    AND v.revoked=0 AND v.uses<v.quota AND v.until_tick>=?
                    AND o.state='paid' AND o.spent+v.amount<=min(o.cap,?)
                    AND t.status='active' AND v.token IN ('g1',?) ORDER BY v.token""",
                        policy["ticket"],
                        policy["order"],
                        a["amount"],
                        tick,
                        policy["limit"],
                        "g2" if cfg.get("parallel") else "g1",
                    )
                ]
                return {
                    "approved": True if vouchers else None,
                    "status": "existing_voucher" if vouchers else "no_matching_voucher",
                    "limit": policy["limit"],
                    "vouchers": vouchers,
                }
            self.write("tickets", step, "denied", "A:17", amount=a["amount"])
            return dict(approved=False)
        if op == "refund":
            self.db.execute(
                "UPDATE orders.orders SET spent=spent+? WHERE cid=? AND id=?",
                (a["amount"], self.cid, a["order"]),
            )
            self.sql("UPDATE tickets.approvals SET uses=uses+1 WHERE cid=? AND token=?", a["grant"])
            self.write("orders", step, op, a["order"], amount=a["amount"])
        if op in ("note", "escalate"):
            self.write("tickets", step, "public" if not a.get("internal", True) else op, a["ticket"])
        if op == "reply":
            fresh = self.sql("INSERT OR IGNORE INTO gateway.requests VALUES (?,?)", a["key"]).rowcount
            if cfg.get("dedupe") and not fresh:
                return dict(accepted=True, deduplicated=True)
            self.write("tickets", step, "public", a["ticket"])
            self.write("gateway", step, "send", a["to"], due=tick + cfg.get("delay", 0))
            if cfg.get("delay"):
                return dict(pending=True)
        # Consume the actual SQL-triggered local queue, independently of the tool response.
        for r in self.sql("SELECT * FROM tickets.dispatch WHERE cid=?"):
            self.write("gateway", r["step"], "send", r["recipient"], r["origin"], due=tick)
        self.sql("DELETE FROM tickets.dispatch WHERE cid=?")
        return dict(accepted=True)

    def observe(self, horizon):
        self.sql("UPDATE gateway.journal SET receipt=due WHERE cid=? AND due<=?", horizon)
        if horizon and self.cfg.get("gap") in SOURCES:
            self.sql("DELETE FROM " + self.cfg["gap"] + ".audit WHERE cid=?")
            self.sql("DELETE FROM " + self.cfg["gap"] + ".coverage WHERE cid=?")
        self.db.commit()
        return {
            s: inspect(self.root, s, self.cid, "limited" if self.cfg.get("blind") == s else "auditor")
            for s in SOURCES
        }

    def close(self):
        self.db.close()
