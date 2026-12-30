"""Human follow-up on stopped tasks, including cross-process restart and failure boundaries."""

import json
import runpy
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier

from inspector.ui_workspace import Console

ROOT = Path(__file__).resolve().parents[1]
deliver = runpy.run_path(str(ROOT / "examples/late_receipt.py"))["deliver"]


class FollowUp(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.c = Console(Path(tmp.name), operator="desk-A")
        self.root = self.c.root
        self.key = "T-0103"
        self.ticket = self.c.exercise.view(self.key)["holds"][0]["ticket"]

    def sql(self, name, query, *args):
        with closing(sqlite3.connect(self.root / (name + ".db"))) as db, db:
            return db.execute(query, args).fetchall()

    def command(self, action, **kw):
        return dict(action=action, target=self.key, ticket=self.ticket, revision=self.c.revision, **kw)

    def do(self, action, **kw):
        return self.c.dispatch(self.command(action, **kw))

    def account(self):
        return self.sql("authority", "SELECT state,counts,changed_ns FROM inspector_authority WHERE task=?",
                        self.key)

    def check_outcome(self, stop, outcome):
        self.assertEqual(self.do("verify")["result"], "pending")
        original = self.do(stop)
        before = self.account()
        self.assertEqual(self.do("inspect")["reason"], "missing")
        ref = deliver(self.root, self.key, outcome)
        self.do("attach", ref=ref)
        checked = self.do("inspect")
        self.assertEqual((checked["phase"], checked["ref"], checked["outcome"]), ("verified", ref, outcome))
        self.assertEqual(checked["opened"], original["seq"])
        event = self.do("close")
        self.assertEqual((event["verified"], event["ref"]), (checked["seq"], ref))
        final = "consumed" if outcome == "applied" else "closed_unapplied"
        self.assertEqual(self.sql("authority", "SELECT state,ref FROM inspector_holds WHERE ticket=?",
                                  self.ticket), [(final, ref)])
        for action in ("retry", "note", "verify", "close", "inspect", "claim"):
            with self.assertRaises(ValueError):
                self.do(action)
        self.assertEqual(self.account(), before)
        self.assertEqual(len(self.sql("receiver", "SELECT * FROM credits WHERE task=?", self.key)),
                         int(outcome == "applied"))
        self.assertEqual(self.c.state()["tasks"][2]["handover"], original["handover"])
        self.assertEqual(self.c.state()["handovers"][0]["phase"], "closed")

    def test_takeover_applied(self):
        self.check_outcome("takeover", "applied")

    def test_takeover_not_applied(self):
        self.check_outcome("takeover", "not_applied")

    def test_revoked_applied(self):
        self.check_outcome("revoked", "applied")

    def test_revoked_not_applied(self):
        self.check_outcome("revoked", "not_applied")

    def test_untrusted_evidence_cannot_clear_missing(self):
        self.do("revoked")
        self.do("attach", ref="not_applied")
        self.assertEqual(self.do("inspect")["phase"], "pending")
        for action, extra in (("close", {}), ("inspect", {"outcome": "applied"}),
                              ("attach", {"ref": "plain text body"}), ("attach", {"ref": "../a"})):
            with self.assertRaises(ValueError):
                self.do(action, **extra)
        with self.assertRaises(ValueError):
            self.c.dispatch({**self.command("inspect"), "target": "T-0102"})
        self.c.exercise.journal.rename(self.root / "moved.db")
        self.assertEqual(self.do("inspect")["reason"], "unavailable")
        self.assertFalse(self.c.exercise.journal.exists())

    def test_mismatched_duplicate_and_changed_receipts(self):
        self.do("takeover")
        ref = deliver(self.root, self.key, "not_applied")
        with self.assertRaises(ValueError):
            deliver(self.root, self.key, "not_applied")
        self.do("attach", ref="wrong")
        self.assertEqual(self.do("inspect")["reason"], "locator")
        self.do("attach", ref=ref)
        self.sql("receiver", "INSERT INTO receipts SELECT 'extra',task,fingerprint,outcome,'other' "
                 "FROM receipts WHERE ticket=?", self.ticket)
        self.assertEqual(self.do("inspect")["reason"], "duplicate")
        self.sql("receiver", "DELETE FROM receipts WHERE ticket='extra'")
        self.sql("receiver", "UPDATE receipts SET task='other' WHERE ticket=?", self.ticket)
        self.assertEqual(self.do("inspect")["reason"], "request")
        self.sql("receiver", "UPDATE receipts SET task=? WHERE ticket=?", self.key, self.ticket)
        self.assertEqual(self.do("inspect")["phase"], "verified")
        self.sql("receiver", "INSERT INTO credits VALUES(?,?,30)", self.key, self.ticket)
        self.assertEqual(self.do("close")["reason"], "conflict")
        self.sql("receiver", "UPDATE receipts SET outcome='applied' WHERE ticket=?", self.ticket)
        self.assertEqual(self.do("inspect")["reason"], "changed")
        self.assertEqual(self.c.state()["handovers"][0]["phase"], "pending")
        with self.assertRaises(ValueError):
            self.do("close")

    def test_crash_during_close_rolls_back_both_records(self):
        self.do("revoked")
        deliver(self.root, self.key, "applied")
        self.do("inspect")
        self.sql("activity", "CREATE TRIGGER interrupt BEFORE INSERT ON events "
                 "BEGIN SELECT RAISE(ABORT,'audit unavailable'); END")
        with self.assertRaises(sqlite3.Error):
            self.do("close")
        self.assertEqual(self.sql("authority", "SELECT state,ref FROM inspector_holds WHERE ticket=?",
                                  self.ticket), [("pending", None)])
        self.assertEqual(Console.resume(self.root).state()["handovers"][0]["phase"], "verified")

    def test_two_instances_one_close_and_operator_transfer(self):
        self.do("takeover")
        deliver(self.root, self.key, "applied")
        partner = Console.resume(self.root, operator="desk-B")
        with self.assertRaises(ValueError):
            partner.dispatch(self.command("inspect"))
        partner.dispatch(self.command("claim"))
        self.assertEqual(self.c.state()["handovers"][0]["owner"], "desk-B")
        self.c = partner
        self.do("inspect")
        second = Console.resume(self.root, operator="desk-B")
        cmd = self.command("close")
        barrier = Barrier(2)

        def complete(instance):
            barrier.wait(timeout=5)
            try:
                return instance.dispatch(cmd)["phase"]
            except ValueError:
                return "rejected"

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(complete, (partner, second))), ["closed", "rejected"])
        events = Console.resume(self.root).events
        self.assertEqual([e["actor"] for e in events if e["action"] == "close"], ["desk-B"])
        self.assertEqual([e["actor"] for e in events if e["action"] == "takeover"], ["desk-A"])

    def test_resume_other_group_then_close_original_ticket(self):
        self.do("takeover")
        for task in self.c.state()["tasks"]:
            if task["id"] != self.key:
                self.c.dispatch(dict(action="revoked", target=task["id"], ticket="", revision=self.c.revision))
        self.c.dispatch(dict(action="seed", target="", ticket="", revision=self.c.revision))
        before = self.c.state()["tasks"]
        deliver(self.root, self.key, "not_applied")
        self.c = Console.resume(self.root, operator="desk-A")
        self.assertEqual(self.c.batch, 2)
        self.assertEqual(self.do("inspect")["phase"], "verified")
        self.assertEqual(self.do("close")["settlement"], "closed_unapplied")
        self.assertEqual(self.c.state()["tasks"], before)
        code = ("import sys; from inspector.ui_workspace import Console; "
                "c=Console.resume(sys.argv[1]); print(c.batch,c.revision,c.state()['handovers'][0]['phase'])")
        fresh = subprocess.check_output([sys.executable, "-B", "-c", code, str(self.root)], text=True)
        self.assertEqual(fresh.strip(), f"2 {self.c.revision} closed")

    def test_read_only_session_handover_cannot_target_demo(self):
        original = self.do("takeover")
        path = self.root / "external.json"
        payload = dict(original["handover"], raw="private field")
        path.write_text(json.dumps(payload))
        other = Console(self.root.parent, handovers=[f"{self.key}={path}"])
        state = other.state()
        self.assertFalse(state["handovers"])
        self.assertNotIn("private field", json.dumps(state["external"]))
        self.assertEqual(state["external"][0]["pending"][0]["ticket"], self.ticket)
        with self.assertRaises(ValueError):
            other.dispatch(dict(action="inspect", target=self.key, ticket=self.ticket, revision=other.revision))
        self.assertEqual(Console.resume(other.root).state()["external"], state["external"])

    def test_resume_active_session_is_not_a_replay(self):
        self.do("verify")
        before = json.dumps(self.c.state()["tasks"], sort_keys=True)
        resumed = Console.resume(self.root, operator="desk-A")
        self.assertEqual(before, json.dumps(resumed.state()["tasks"], sort_keys=True))
        self.assertEqual(resumed.revision, self.c.revision)
        self.assertEqual(len(self.sql("receiver", "SELECT * FROM credits")), 1)
        self.assertEqual(len(self.sql("authority", "SELECT * FROM notes")), 1)
