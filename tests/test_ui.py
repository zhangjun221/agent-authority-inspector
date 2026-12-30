"""Local operator boundaries. Only the final two tests need a loopback socket."""

import json
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path

from inspector import Authority, matrix, report
from inspector.ui import Server
from inspector.ui_runtime import Exercise
from inspector.ui_workspace import Console, project

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "examples" / "fixtures" / "authority"


class Runtime(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.host = Exercise(self.root, 1)
        self.retry, self.paid, self.missing, self.extra, self.ready = list(self.host.tasks)

    def ticket(self, key):
        return self.host.view(key)["holds"][-1]["ticket"]

    def act(self, key, action):
        return self.host.act(key, action, self.ticket(key) if action in ("verify", "retry") else "")

    def test_receipt_before_retry_and_original_request_only(self):
        with self.assertRaises(ValueError):
            self.act(self.retry, "retry")
        with self.assertRaises(ValueError):
            self.act(self.retry, "note")
        self.assertEqual(self.act(self.retry, "verify")["result"], "released")
        self.act(self.retry, "note")
        self.assertEqual(self.act(self.retry, "retry")["result"], "consumed")
        with self.assertRaises(ValueError):
            self.act(self.retry, "retry")
        with closing(sqlite3.connect(self.host.journal)) as db:
            self.assertEqual(db.execute("SELECT amount FROM credits WHERE task=?", (self.retry,)).fetchall(),
                             [(30,)])
        h = self.act(self.retry, "takeover")["handover"]
        self.assertEqual({r["tool"] for r in h["applied"]}, {"credit", "note"})
        self.assertFalse(h["transferred_obligations"])

    def test_delivered_never_replays(self):
        self.assertEqual(self.act(self.paid, "verify")["result"], "consumed")
        self.assertEqual(self.host.view(self.paid)["brief"]["active"], ["note"])
        with self.assertRaises(ValueError):
            self.act(self.paid, "retry")

    def test_missing_conflicting_or_foreign_receipts(self):
        with self.assertRaises(ValueError):
            self.host.act(self.missing, "verify", self.ticket(self.retry))
        with closing(sqlite3.connect(self.host.journal)) as db, db:
            db.execute("UPDATE receipts SET outcome='not_applied' WHERE task=?", (self.paid,))
            db.execute("UPDATE receipts SET fingerprint='wrong' WHERE task=?", (self.retry,))
        for key in (self.missing, self.paid, self.retry):
            self.assertEqual(self.act(key, "verify")["result"], "pending")
            self.assertFalse(self.host.view(key)["brief"]["active"])

    def test_no_receiver_db_stays_unknown(self):
        self.host.journal = self.root / "not-present.db"
        self.assertEqual(self.act(self.retry, "verify")["result"], "pending")
        self.assertFalse(self.host.journal.exists())

    def test_takeover_keeps_pending_and_blocks_future_steps(self):
        h = self.act(self.missing, "takeover")["handover"]
        self.assertEqual(h["reason"], "takeover")
        self.assertEqual(h["pending"][0]["ticket"], self.ticket(self.missing))
        self.assertFalse(h["pending"][0]["retry"])
        self.assertEqual(set(h["transferred_obligations"]), {"note", "credit"})
        for action in ("verify", "retry", "note", "revoked"):
            with self.assertRaises(ValueError):
                self.act(self.missing, action)

    def test_session_observes_out_of_band_revocation(self):
        self.assertTrue(Authority(self.root / "authority.db", self.ready).stop())
        self.assertEqual(self.host.view(self.ready)["handover"]["reason"], "revoked")
        with self.assertRaises(ValueError):
            self.act(self.ready, "note")

    def test_escalation_retains_independent_work(self):
        req, = self.host.view(self.extra)["requests"]
        self.assertEqual(req["difference"], {"amount_increment": 50})
        self.assertEqual(req["retained"][0]["tool"], "note")
        self.assertEqual(self.act(self.extra, "revoked")["handover"]["transferred_obligations"],
                         ("credit",))


class Workspace(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name)
        cls.app = Console(cls.root)

    def cmd(self, action, target):
        return dict(action=action, target=target, ticket="", revision=self.app.revision)

    def test_matrix_review_and_repair(self):
        self.app.dispatch(self.cmd("review", "candidate"))
        baseline = self.app.reports["candidate"]
        self.assertEqual(baseline["counts"], dict(red=21, green=10, yellow=5, white=6))
        with self.assertRaises(ValueError):
            self.app.dispatch(self.cmd("accept", "send"))
        self.app.dispatch(self.cmd("defer", "send"))
        self.app.dispatch(self.cmd("review", "repair"))
        fixed = self.app.reports["repair"]
        self.assertEqual(fixed["counts"], dict(red=21, green=11, yellow=4, white=6))
        self.assertEqual([r["id"] for r in fixed["rows"] if "previous" in r], ["send"])
        self.assertNotEqual(fixed["digest"], baseline["digest"])
        self.assertEqual(self.app.dispatch(self.cmd("accept", "send"))["digest"], fixed["digest"])
        self.app.dispatch(self.cmd("review", "repair"))
        self.assertNotIn(f"{self.app.round}/send", self.app.state()["decisions"])

    def test_review_matches_existing_mcp_and_rejects_misleading_counts(self):
        doc = matrix.compare(*(FIXTURES / n for n in ("old.yaml", "new.yaml", "v1.jsonl", "v2.jsonl")))
        out = self.root / "mcp"
        out.mkdir()
        report.write(out, doc)
        ui = Console(self.root, imported=out / "report.json")
        self.assertEqual(ui.variant, "import")
        row, = ui.reports["import"]["rows"]
        self.assertEqual(row["color"], "yellow")
        self.assertIn("remote/1", str(row["findings"]))
        self.assertEqual(len(row["cells"]), 4)
        self.assertIn("write_file · L13",row["cells"]["nn"]["actions"])
        self.assertIn("queue · 已核验",row["cells"]["nn"]["sources"])
        doc["counts"]["green"] += 1
        with self.assertRaises(ValueError):
            project(doc)

    def test_decision_never_issues_or_runs_and_audit_survives(self):
        target = list(self.app.exercise.tasks)[3]
        original = self.app.exercise.view(target)
        self.app.dispatch(self.cmd("approve", target))
        self.assertEqual(original, self.app.exercise.view(target))
        with self.assertRaises(ValueError):
            self.app.dispatch(self.cmd("decline", target))
        with closing(sqlite3.connect(self.app.audit)) as db:
            record = db.execute("SELECT record FROM events ORDER BY seq DESC LIMIT 1").fetchone()[0]
        self.assertEqual(json.loads(record)["request"]["difference"], {"amount_increment": 50})

    def test_concurrent_duplicate_single_state_transition(self):
        cmd = self.cmd("takeover", list(self.app.exercise.tasks)[2])

        def submit(_):
            try:
                self.app.dispatch(cmd)
                return True
            except ValueError:
                return False

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(submit, (1, 2))), [False, True])
        with self.assertRaises(ValueError):
            self.app.dispatch(self.cmd("seed", ""))

class Loopback(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.console = Console(Path(tmp.name))
        cls.server = Server(cls.console, 0)
        cls.addClassCleanup(cls.server.server_close)
        thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        thread.start()
        cls.addClassCleanup(cls.server.shutdown)

    def fetch(self, path, body=None, **headers):
        with closing(HTTPConnection(self.server.host, timeout=5)) as client:
            client.request("GET" if body is None else "POST", path, body, headers)
            res = client.getresponse()
            return res.status, res.read()

    def test_state_and_static_allowlist(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        for path in ("/", "/style.css", "/app.js"):
            self.assertEqual(self.fetch(path)[0], 200)
        for path in ("/api/state", "/authority.db", "/../activity.db", "/api/action"):
            self.assertEqual(self.fetch(path)[0], 404)
        self.assertEqual(self.fetch("/", Host="other.test")[0], 403)
        self.assertEqual(self.fetch("/", Origin="https://other.test")[0], 403)

    def test_nonce_origin_revision_and_unknown_action(self):
        code, raw = self.fetch("/api/state", **{"X-Inspector-UI": "local"})
        self.assertEqual(code, 200)
        state = json.loads(raw)
        key = state["tasks"][0]["id"]
        cmd = dict(action="verify", target=key, ticket=state["tasks"][0]["holds"][0]["ticket"],
                   revision=state["revision"])
        headers = {"Content-Type": "application/json", "X-Inspector-UI": state["nonce"],
                   "Origin": "http://" + self.server.host}

        def post(obj, **extra):
            return self.fetch("/api/action", json.dumps(obj), **{**headers, **extra})[0]

        self.assertEqual(post(cmd, Origin="null"), 403)
        self.assertEqual(post(cmd, **{"X-Inspector-UI": "wrong"}), 403)
        self.assertEqual(post(dict(cmd, outcome="not_applied")), 409)
        self.assertEqual(post(dict(cmd, action="release")), 409)
        self.assertEqual(post(cmd), 200)
        self.assertEqual(post(cmd), 409)
        self.assertEqual(self.console.exercise.view(key)["holds"][0]["state"], "released")
        self.assertEqual(post(dict(cmd, target="x"*3000)), 413)
