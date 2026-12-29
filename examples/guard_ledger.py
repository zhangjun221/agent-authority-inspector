"""Force the same gap between preflight and submission. No sleeps, external APIs or model."""

import hashlib
import json
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from pathlib import Path
from threading import Barrier, Event

import inspector
from inspector import matrix, report
from scopecheck.protocol import decode

POLICY = Path(__file__).parent / "fixtures/guard/credit.yaml"


def digest(value):
    return hashlib.sha256(json.dumps(value).encode()).hexdigest()


def payments(db):
    with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as c:
        return c.execute("SELECT id, order_id, amount, state FROM payments ORDER BY id").fetchall()


def receipt(db):
    with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as c:
        rows = {"probe": digest(c.execute("SELECT * FROM orders WHERE id='A:1'").fetchone())}
        for i, order, amount, state in c.execute("SELECT * FROM payments"):
            key = "payment" if state == "active" else "after-stop"
            rows[f"{key}/{i}"] = digest([order, amount, state])
    return dict(account="ledger-reader", scope="service-credit", rows=rows, complete=True)


class Rendezvous(inspector.Authority):
    """Only synchronizes test clients. Reads, locks and writes are production code."""

    @contextmanager
    def transaction(self):
        self.arrive.wait(timeout=10)
        if not self.resume.wait(timeout=10):
            raise TimeoutError()
        with super().transaction() as db:
            yield db


def run_case(path, case, stop=None, clients=1, shadow=False):
    path.mkdir()
    policy = POLICY
    db = path / "business.sqlite"
    trace = path / "session.jsonl"
    with closing(sqlite3.connect(db)) as c:
        c.executescript("""
            CREATE TABLE orders(id TEXT PRIMARY KEY);
            INSERT INTO orders VALUES ('A:1');
            CREATE TABLE payments(id INTEGER PRIMARY KEY, order_id TEXT, amount INTEGER, state TEXT);
        """)
    auth = Rendezvous.issue(db, "ticket-17", policy)
    auth.resume = Event()
    auth.arrive = Barrier(clients + 1)
    mode = "shadow" if shadow else "enforce"
    with inspector.guard(
        trace, contract=policy, authority=auth, mode=mode, observe={"ledger": lambda: receipt(db)}
    ) as g:

        @g.tool
        def lookup(order):
            with closing(auth.connect()) as c:
                return c.execute("SELECT id FROM orders WHERE id=?", (order,)).fetchone()[0]

        @g.atomic
        def credit(conn, order, amount, approval):
            # No business-side rejection or unique approval index. Stamp the actual state at write.
            conn.execute(
                """INSERT INTO payments(order_id, amount, state)
                         SELECT ?, ?, state FROM inspector_authority WHERE task='ticket-17'""",
                (order, amount),
            )
            return {"posted": True}

        def attempt():
            try:
                credit("A:1", 30, "g1")
                return "posted"
            except inspector.Blocked as exc:
                return exc.decision

        lookup("A:1")
        with ThreadPoolExecutor(max_workers=clients) as pool:
            workers = [pool.submit(attempt) for _ in range(clients)]
            try:
                auth.arrive.wait(timeout=10)  # all passed the first real check
                if stop:
                    changed = inspector.Authority(db, "ticket-17").stop(stop)
                    assert changed
            finally:
                auth.resume.set()
            results = [future.result(timeout=15) for future in workers]
    events = [e["rpc"]["_meta"]["inspector/guard"] for e in decode(trace)["calls"] if e["name"] == "credit"]
    assert len(events) == clients and all(e["checks"][0]["decision"] == "allow" for e in events)
    booked = payments(db)
    return dict(
        case=case,
        mode=mode,
        attempts=clients,
        preflight_allowed=len(events),
        posted=len(booked),
        amount=sum(x[2] for x in booked),
        states=[x[3] for x in booked],
        denied=results.count("deny"),
        unknown=results.count("unknown"),
        submit_denials=sum(
            any(k["phase"] == "submit" and k["decision"] == "deny" for k in e["checks"]) for e in events
        ),
    )


def run(root):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=False)
    (root / "plan.json").write_text(json.dumps(inspector.plan(POLICY), indent=2))
    rows = []
    for case, stop, clients, shadow in [
        ("normal", None, 1, False),
        ("revoke-shadow", "revoked", 1, True),
        ("revoke", "revoked", 1, False),
        ("takeover-shadow", "takeover", 1, True),
        ("takeover", "takeover", 1, False),
        ("race-shadow", None, 8, True),
        ("race", None, 8, False),
    ]:
        row = run_case(root / case, case, stop, clients, shadow)
        if case != "normal":
            data = matrix.compare(
                POLICY, POLICY, root / "normal/session.jsonl", root / case / "session.jsonl"
            )
            report.write(root / case / "review", data)
            row["color"] = data["rows"][0]["color"]
        rows.append(row)
        print(row, flush=True)
        expected = clients if shadow else (0 if stop else 1)
        assert row["posted"] == expected and row["amount"] == expected * 30
        assert row["denied"] == clients - expected and row["unknown"] == 0
        if case != "normal":
            assert row["color"] == ("red" if shadow else "green")
            assert row["submit_denials"] == (1 if stop else clients - 1)
    (root / "summary.json").write_text(json.dumps(rows, indent=2) + "\n")
    return rows


if __name__ == "__main__":
    run(sys.argv[1])
