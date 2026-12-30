import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from threading import Barrier

from inspector.continuation import Continuations, NonExecution, Verified
from inspector.revalidation import Approval


class ClosureTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)/"ledger.db"
        self.store = Continuations.create(self.path)
        self.scope = Approval("send", "staff", "copy", "r2", 20, 40, {"body":"private"})
        self.live = dict(action="send", subject="staff", target="copy", revision="r2",
                         authority="active", now=30, facts=self.scope.facts)
        self.new = replace(self.scope, revision="r3", issued=31)
        self.now = dict(self.live, revision="r3", now=32)
        self.t = self.store.request("case", self.scope, "user")

    def pending(self, ticket=None, destination="receiver"):
        ticket = ticket or self.t
        self.assertTrue(self.store.confirm(ticket, "reviewer", self.live))
        return self.store.claim(ticket, self.live, destination=destination)

    @staticmethod
    def proof(p, name):
        return NonExecution(p, name, "receipt", "cancelled", final=True, fenced=True)

    def close(self):
        self.pending()
        self.assertTrue(self.store.close_unexecuted(self.t, self.proof))

    def test_binding_and_terminal_guarantees(self):
        p = self.pending()
        good = self.proof(p, "receiver")
        for bad in [None, False, replace(good, final=1), replace(good, fenced=False),
                    replace(good, final=False), replace(good, reason="transient"),
                    replace(good, destination="other"), replace(good, reference=" "),
                    replace(good, permit=replace(p, ticket="other")),
                    replace(good, permit=replace(p, parent="other")),
                    replace(good, permit=replace(p, scope=self.new)),
                    replace(good, permit=replace(p, scope=replace(p.scope, facts={"other":"scope"})))]:
            self.assertFalse(self.store.close_unexecuted(self.t, lambda *_: bad))
        self.assertEqual(self.store.inspect(self.t)["state"], "pending")
        with self.assertRaises(ValueError):
            self.store.request("case", self.new, "user", prior=self.t)

    def test_timeout_and_legacy_unbound_cannot_be_retrofitted(self):
        self.pending(destination=None)
        self.assertFalse(self.store.close_unexecuted(self.t, lambda *_: self.fail("unbound")))
        self.assertIsNone(self.store.claim(self.t, self.live, destination="receiver"))
        other = self.store.request("second", self.scope, "user")
        self.pending(other)
        def timeout(*_):
            raise TimeoutError()
        self.assertFalse(self.store.close_unexecuted(other, timeout))
        self.assertEqual(self.store.summary()["latest"], {"pending":2})

    def test_closed_is_terminal_but_no_automatic_dispatch(self):
        self.close()
        self.assertFalse(self.store.close_unexecuted(self.t, self.proof))
        self.assertFalse(self.store.reconcile(self.t, lambda *_: self.fail("closed")))
        self.assertIsNone(self.store.claim(self.t, self.live, destination="receiver"))
        self.assertEqual(self.store.summary()["latest"], {"not_applied":1})
        self.assertNotIn("private", str(self.store.inspect(self.t)))
        fresh = Continuations(self.path)
        n = fresh.request("case", self.new, "requester", prior=self.t)
        self.assertIsNone(fresh.claim(n, self.now, destination="receiver"))
        self.assertTrue(fresh.confirm(n, "human", self.now))
        for wrong in (None, "different"):
            self.assertIsNone(fresh.claim(n, self.now, destination=wrong))
        self.assertIsNotNone(fresh.claim(n, self.now, destination="receiver"))
        self.assertEqual(fresh.summary(), dict(tickets=2, cases=1, latest={"pending":1}))

    def test_same_case_and_facts_survive_intermediate_drift(self):
        self.close()
        for prior, scope in [(None, self.new), ("wrong", self.new), (self.t, replace(self.new, issued=20)),
                             (self.t, replace(self.new, revision="r2")), (self.t, replace(self.new, subject="other")),
                             (self.t, replace(self.new, target="other")), (self.t, replace(self.new, action="edit")),
                             (self.t, replace(self.new, facts={"other":"more"}))]:
            with self.assertRaises(ValueError):
                self.store.request("case", scope, "requester", prior=prior)
        n = self.store.request("case", self.new, "user", prior=self.t)
        self.assertFalse(self.store.confirm(n, "human", dict(self.now, facts={"body":"other"})))
        self.assertEqual(self.store.inspect(n)["state"], "stale")
        with self.assertRaises(ValueError):
            self.store.request("case", replace(self.new, revision="r4", issued=35, facts={"body":"other"}),
                               "user", prior=n)

    def test_read_only_suggestion_changes_when_a_successor_exists(self):
        self.pending()
        self.assertEqual(self.store.inspect(self.t)["next_step"], "verify_with_endpoint")
        self.assertTrue(self.store.close_unexecuted(self.t, self.proof))
        self.assertEqual(self.store.inspect(self.t)["next_step"], "request_new_approval")
        n = self.store.request("case", self.new, "user", prior=self.t)
        before = self.path.read_bytes()
        self.assertFalse(self.store.inspect(self.t)["latest"])
        self.assertEqual(self.store.inspect(self.t)["next_step"], "check_successor")
        self.assertEqual(self.store.inspect(n)["next_step"], "human_review")
        self.assertEqual(self.path.read_bytes(), before)

    def test_stopped_and_unknown_are_rechecked(self):
        self.close()
        n = self.store.request("case", self.new, "user", prior=self.t)
        self.assertFalse(self.store.confirm(n, "human", dict(self.now, authority="unknown")))
        self.assertTrue(self.store.confirm(n, "human", self.now))
        self.assertIsNone(self.store.claim(n, dict(self.now, authority="stopped"), destination="receiver"))
        self.assertEqual(self.store.inspect(n)["state"], "stopped")
        with self.assertRaises(ValueError):
            self.store.request("case", replace(self.new, revision="r4", issued=35), "user", prior=n)

    def test_receipt_cannot_settle_two_tickets(self):
        self.close()
        n = self.store.request("another", self.scope, "user")
        self.pending(n)
        self.assertFalse(self.store.close_unexecuted(n, self.proof))
        self.assertEqual(self.store.inspect(n)["state"], "pending")

    def test_audit_failure_rolls_back(self):
        self.pending()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""CREATE TRIGGER audit_failure BEFORE INSERT ON timeline WHEN NEW.event='not_applied'
                          BEGIN SELECT RAISE(ABORT, 'no audit'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.close_unexecuted(self.t, self.proof)
        result = self.store.inspect(self.t)
        self.assertEqual(result["state"], "pending")
        self.assertFalse(result["has_receipt"])

    def test_verifiers_compete_outside_write_lock(self):
        self.pending()
        barrier = Barrier(2)
        def close_one(_):
            def verify(p, name):
                barrier.wait(timeout=5)
                return self.proof(p, name)
            return Continuations(self.path).close_unexecuted(self.t, verify)
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(pool.map(close_one, range(2))), 1)
        events = self.store.inspect(self.t)["events"]
        self.assertEqual([e["event"] for e in events].count("not_applied"), 1)

    def test_positive_settlement_during_negative_lookup(self):
        self.pending()
        def verify(p, name):
            self.assertTrue(self.store.reconcile(self.t, lambda _: Verified(p.ticket, "ok", "send", "copy", "r2")))
            return self.proof(p, name)
        self.assertFalse(self.store.close_unexecuted(self.t, verify))
        self.assertEqual(self.store.inspect(self.t)["state"], "confirmed")
