import json
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from pathlib import Path

from inspector.continuation import Continuations, Verified
from inspector.revalidation import Approval


class FollowOn(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "continuations.db"
        self.store = Continuations.create(self.path)
        self.scope = Approval("notify", "staff", "item", "r2", 20, 40, {"version":"sensitive"})
        self.live = dict(action="notify", subject="staff", target="item", revision="r2",
                         authority="active", now=30, facts=dict(self.scope.facts))
        self.ticket = self.store.request("original", self.scope, "desk")

    def approve(self):
        self.assertTrue(self.store.confirm(self.ticket, "staff", self.live))

    def claim(self):
        self.approve()
        self.assertIsNotNone(self.store.claim(self.ticket, self.live))

    def proof(self, ref="verified-1"):
        return Verified(self.ticket, ref, "notify", "item", "r2")

    def test_no_implicit_approval(self):
        self.assertIsNone(self.store.claim(self.ticket, self.live))
        self.assertIsNone(self.store.claim("original", self.live))
        self.assertFalse(self.store.confirm("original", "staff", self.live))
        self.assertEqual(self.store.inspect(self.ticket)["state"], "requested")

    def test_parallel_confirmation_then_single_claim(self):
        def run(fn):
            with ThreadPoolExecutor(max_workers=8) as pool:
                return sum(pool.map(lambda i:fn(Continuations(self.path)), range(16)))
        self.assertEqual(run(lambda db:db.confirm(self.ticket,"staff",self.live)), 1)
        self.assertEqual(run(lambda db:db.claim(self.ticket,self.live) is not None), 1)
        self.assertEqual(run(lambda db:db.reconcile(self.ticket,lambda _:self.proof())), 1)

    def test_stale_renewal_cannot_expand_or_replay(self):
        self.approve()
        self.assertIsNone(self.store.claim(self.ticket, dict(self.live,now=40)))
        self.assertIsNone(self.store.claim(self.ticket, self.live))
        new = replace(self.scope, revision="r3", issued=41, expires=50)
        for invalid in (self.scope, replace(new,subject="agent"), replace(new,action="other"),
                        replace(new,target="other"), replace(new,issued=1)):
            with self.assertRaises(ValueError):
                self.store.request("original",invalid,"desk",prior=self.ticket)
        replacement = self.store.request("original",new,"desk",prior=self.ticket)
        self.assertIsNone(self.store.claim(replacement,dict(self.live,now=42,revision="r3")))
        self.assertEqual(self.store.summary(),dict(tickets=2,cases=1,latest=dict(requested=1)))

    def test_unknown_before_action_can_be_resolved(self):
        self.approve()
        self.assertIsNone(self.store.claim(self.ticket,dict(self.live,authority="unknown")))
        self.assertEqual(self.store.summary()["latest"], {"needs_evidence":1})
        self.assertIsNotNone(self.store.claim(self.ticket,self.live))

    def test_unknown_after_claim_stays_pending(self):
        self.claim()
        def timeout(_):
            raise TimeoutError()
        self.assertFalse(self.store.reconcile(self.ticket,timeout))
        reopened = Continuations(self.path)
        self.assertIsNone(reopened.claim(self.ticket,self.live))
        with self.assertRaises(ValueError):
            reopened.request("original",replace(self.scope,revision="r3"),"desk",prior=self.ticket)
        self.assertFalse(reopened.stop(self.ticket,"staff"))
        self.assertEqual(reopened.inspect(self.ticket)["state"],"pending")

    def test_no_cross_ticket_settlement(self):
        self.claim()
        for k in ("action","target","ticket","revision","reference"):
            proof = replace(self.proof(),**{k:"" if k=="reference" else "other"})
            self.assertFalse(self.store.reconcile(self.ticket,lambda _:proof))
        self.assertTrue(self.store.reconcile(self.ticket,lambda _:self.proof()))
        other = self.store.request("another",self.scope,"desk")
        self.store.confirm(other,"staff",self.live)
        self.store.claim(other,self.live)
        self.assertFalse(self.store.reconcile(other,lambda _:replace(self.proof(),ticket=other)))
        self.assertEqual(self.store.inspect(other)["state"],"pending")

    def test_stop_is_terminal(self):
        self.approve()
        self.assertTrue(self.store.stop(self.ticket,"operator"))
        self.assertIsNone(self.store.claim(self.ticket,self.live))
        with self.assertRaises(ValueError):
            self.store.request("original",replace(self.scope,revision="r3"),"desk",prior=self.ticket)

    def test_audit_failure_rolls_back_claim(self):
        self.approve()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""CREATE TRIGGER fail_step BEFORE INSERT ON timeline WHEN NEW.event='pending'
                          BEGIN SELECT RAISE(ABORT,'test audit failure'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.claim(self.ticket,self.live)
        self.assertEqual(self.store.inspect(self.ticket)["state"],"approved")

    def test_never_recreate_lost_store(self):
        with self.assertRaises(FileExistsError):
            Continuations.create(self.path)
        self.path.unlink()
        with self.assertRaises(sqlite3.OperationalError):
            self.store.claim(self.ticket,self.live)
        self.assertFalse(self.path.exists())

    def test_status_read_only(self):
        self.claim()
        self.store.reconcile(self.ticket,lambda _:self.proof())
        before = self.path.read_bytes()
        for data in (self.store.summary(), self.store.inspect(self.ticket)):
            for hidden in ("sensitive", "verified-1", self.ticket):
                self.assertNotIn(hidden, json.dumps(data))
        self.assertEqual(self.path.read_bytes(), before)
