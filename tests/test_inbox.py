import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from threading import Barrier

from inspector.continuation import Continuations, ExecutionInbox, Verified
from inspector.revalidation import Approval


class InboxTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = Continuations.create(self.root/"host.db")
        self.box = ExecutionInbox.create(self.root/"inbox.db", allow_early=True)
        self.scope = Approval("notify", "staff", "form", "r1", 10, 20, {"copy":"sample"})
        self.live = dict(action="notify",subject="staff",target="form",revision="r1",
                         authority="active",now=12,facts=self.scope.facts)
        self.t = self.store.request("parent", self.scope, "user")
        self.assertTrue(self.store.confirm(self.t, "staff", self.live))

    def claim(self):
        return self.box.claim(self.store,self.t,self.live)

    def race(self, operation):
        ready = Barrier(2)

        def run(fn):
            box = ExecutionInbox(self.box.path)
            ready.wait(timeout=5)
            return fn(box)

        with ThreadPoolExecutor(2) as pool:
            return tuple(pool.map(run, [operation,
                                        lambda box: box.withdraw(self.store, self.t, "staff")]))

    def test_register_and_early_cancel_serialize(self):
        packet = self.claim()
        _, cancelled = self.race(lambda box: box.register(packet))
        self.assertTrue(cancelled)
        self.assertFalse(self.box.register(packet))
        self.assertFalse(self.box.start(packet, self.live))
        self.assertEqual(self.box.status(packet.permit), "cancelled")

    def test_execution_and_withdrawal_have_only_one_winner(self):
        packet = self.claim()
        self.assertTrue(self.box.register(packet))
        started, cancelled = self.race(lambda box: box.start(packet, self.live))
        self.assertNotEqual(started, cancelled)
        self.assertEqual(self.box.status(packet.permit), "started" if started else "cancelled")
        self.assertEqual(self.store.inspect(self.t)["state"], "pending" if started else "not_applied")
        self.assertFalse(self.box.start(packet, self.live))

    def test_stop_before_start_persists_across_reopen(self):
        for reason in ("revoked", "takeover"):
            ticket = self.store.request(reason, self.scope, "staff")
            self.assertTrue(self.store.confirm(ticket, "reviewer", self.live))
            packet = self.box.claim(self.store, ticket, self.live)
            self.assertTrue(self.box.register(packet))
            self.assertFalse(self.box.start(packet, dict(self.live, authority=reason, facts=None)))
            self.assertFalse(ExecutionInbox(self.box.path).start(packet, self.live))
            self.assertEqual(self.store.inspect(ticket)["state"], "pending")

    def test_default_requires_prior_registration(self):
        self.box = ExecutionInbox.create(self.root/"default.db")
        packet = self.claim()
        self.assertFalse(self.box.withdraw(self.store,self.t,"reviewer"))
        self.assertEqual(self.store.inspect(self.t)["next_step"], "verify_withdrawal_or_effect")
        self.assertTrue(self.box.register(packet))
        self.assertTrue(self.box.withdraw(self.store,self.t,"reviewer"))
        self.assertFalse(self.box.start(packet,self.live))

    def test_cancel_before_delivery_without_reissuing_a_lost_envelope(self):
        self.claim()
        reopened = ExecutionInbox(self.box.path)
        self.assertIsNone(reopened.claim(self.store,self.t,self.live))
        self.assertFalse(self.store.close_unexecuted(self.t,reopened.verify))
        self.assertTrue(reopened.withdraw(self.store,self.t,"on-call"))
        record = self.store.inspect(self.t)
        self.assertEqual(record["state"],"not_applied")
        self.assertEqual(record["events"][-2]["actor"],"on-call")
        self.assertEqual(record["next_step"],"request_new_approval")
        self.assertEqual(self.store.summary()["tickets"],1)
        self.assertNotIn("sample",str(record))

    def test_late_packets_never_replace_a_cancelled_entry(self):
        packet = self.claim()
        self.assertTrue(self.box.withdraw(self.store,self.t,"staff"))
        other = ExecutionInbox(self.box.path)
        self.assertFalse(other.register(packet))
        self.assertFalse(other.start(packet,self.live))
        self.assertFalse(other.withdraw(self.store,self.t,"staff"))
        self.assertEqual(other.verify(packet.permit,other.destination),
                         self.box.verify(packet.permit,self.box.destination))

    def test_denied_when_different_or_recreated_inbox(self):
        packet = self.claim()
        self.box.path.rename(self.root/"original.db")
        replacement = ExecutionInbox.create(self.box.path,allow_early=True)
        self.assertNotEqual(self.box.destination,replacement.destination)
        self.assertFalse(replacement.withdraw(self.store,self.t,"staff"))
        self.assertFalse(replacement.register(packet))
        self.assertFalse(self.box.withdraw(self.store,self.t,"staff"))
        with self.assertRaises(ValueError):
            self.box.register(packet)
        self.assertEqual(self.store.inspect(self.t)["state"],"pending")
        self.assertTrue(ExecutionInbox(self.root/"original.db").withdraw(self.store,self.t,"staff"))

    def test_missing_or_unenrolled_never_fabricates_proof(self):
        self.assertFalse(self.box.withdraw(self.store,self.t,"staff"))
        self.store.claim(self.t,self.live)
        self.assertFalse(self.box.withdraw(self.store,self.t,"staff"))
        self.box.path.unlink()
        with self.assertRaises(sqlite3.OperationalError):
            ExecutionInbox(self.box.path)
        self.assertFalse(self.box.path.exists())

    def test_original_submission_cannot_be_modified(self):
        packet = self.claim()
        self.assertTrue(self.box.register(packet))
        wrong = replace(packet,permit=replace(packet.permit,parent="other"))
        self.assertFalse(self.box.start(wrong,self.live))
        self.assertIsNone(self.box._cancel(wrong.permit,self.box.destination))
        self.assertTrue(self.box.start(packet,self.live))
        self.assertFalse(self.box.start(packet,self.live))
        self.assertFalse(self.box.withdraw(self.store,self.t,"staff"))
        self.assertEqual(self.store.inspect(self.t)["state"],"pending")
        self.assertTrue(self.store.reconcile(self.t,lambda p: Verified(p.ticket,"done","notify","form","r1")))

    def test_missing_evidence_can_be_refreshed(self):
        packet = self.claim()
        self.assertTrue(self.box.register(packet))
        self.assertFalse(self.box.start(packet,dict(self.live,authority="unknown")))
        self.assertTrue(self.box.start(packet,self.live))

    def test_stale_or_revoked_on_arrival_is_sticky_across_restarts(self):
        for i,diff in enumerate([dict(authority="stopped"),dict(now=20),dict(target="elsewhere"),
                                 dict(facts={"copy":"different"}), dict(target="changed", facts=None)]):
            with self.subTest(change=diff):
                ticket = self.store.request("other"+str(i),self.scope,"staff")
                self.assertTrue(self.store.confirm(ticket,"staff",self.live))
                packet = self.box.claim(self.store,ticket,self.live)
                self.assertTrue(self.box.register(packet))
                self.assertFalse(self.box.start(packet,dict(self.live,**diff)))
                reopened = ExecutionInbox(self.box.path)
                self.assertFalse(reopened.start(packet,self.live))
                self.assertFalse(self.store.close_unexecuted(ticket,reopened.verify))
                self.assertTrue(reopened.withdraw(self.store,ticket,"staff"))

    def test_lost_reply_recovered_without_second_cancel(self):
        self.claim()
        class NoReply(ExecutionInbox):
            def verify(self,*_):
                raise TimeoutError()
        self.assertFalse(NoReply(self.box.path).withdraw(self.store,self.t,"staff"))
        self.assertEqual(self.store.inspect(self.t)["state"],"pending")
        self.assertTrue(self.store.close_unexecuted(self.t,self.box.verify))
        self.assertFalse(self.store.close_unexecuted(self.t,self.box.verify))

    def test_bad_withdrawal_actor_does_not_touch_receiver(self):
        packet = self.claim()
        with self.assertRaises(ValueError):
            self.box.withdraw(self.store,self.t," ")
        self.assertTrue(self.box.register(packet))

    def test_host_settlement_rollback_keeps_endpoint_closed(self):
        packet = self.claim()
        with closing(sqlite3.connect(self.store.path)) as db,db:
            db.execute("""CREATE TRIGGER audit_fail BEFORE INSERT ON timeline WHEN NEW.event='not_applied'
                          BEGIN SELECT RAISE(ABORT,'write failed'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.box.withdraw(self.store,self.t,"staff")
        self.assertFalse(self.box.register(packet))
        self.assertEqual(self.store.inspect(self.t)["state"],"pending")
        with closing(sqlite3.connect(self.store.path)) as db,db:
            db.execute("DROP TRIGGER audit_fail")
        self.assertTrue(self.store.close_unexecuted(self.t,self.box.verify))

    def test_receiver_audit_rollback_does_not_unlock_renewal(self):
        self.claim()
        with closing(sqlite3.connect(self.box.path)) as db,db:
            db.execute("""CREATE TRIGGER no_log BEFORE INSERT ON transitions
                          BEGIN SELECT RAISE(ABORT,'write failed'); END""")
        self.assertFalse(self.box.withdraw(self.store,self.t,"staff"))
        self.assertFalse(self.store.close_unexecuted(self.t,self.box.verify))
        with self.assertRaises(ValueError):
            self.store.request("parent",replace(self.scope,revision="r2",issued=13),"user",prior=self.t)

    def test_conflicting_started_record_keeps_case_pending(self):
        packet = self.claim()
        self.assertTrue(self.box.register(packet))
        with closing(sqlite3.connect(self.box.path)) as db,db:
            db.execute("INSERT INTO transitions(ticket,event) VALUES(?,'started')",(self.t,))
        self.assertFalse(self.box.withdraw(self.store,self.t,"staff"))
        self.assertFalse(self.box.start(packet,self.live))
        self.assertFalse(self.store.close_unexecuted(self.t,self.box.verify))
