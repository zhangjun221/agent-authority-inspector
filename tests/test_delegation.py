"""Static attenuation, cross-process accounting, human closeout and legacy compatibility."""
import asyncio
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier

from inspector import Authority, Blocked, Receipt, Session, guard
from inspector.live import LiveConsole, Monitor, publish_receipt
from inspector.projection import load


PARENT = dict(allow=["send", "log"], rules=[
    dict(tool="log", max=2), dict(tool="send", path="args.item", **{"in": ["A", "B"]}, max=2)])
CHILD = dict(allow=["send"], rules=[dict(tool="send", path="args.item", equals="A", max=2)])


class Delegation(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.db = self.folder/"auth.db"
        self.owner = Authority.issue(self.db, "main", PARENT)
        self.child = Authority.delegate(self.db, "main", "job", CHILD)

    def spend(self, auth, name, contract=CHILD, item="A", sync=None):
        with guard(self.folder/(name+".jsonl"), contract=contract, authority=auth) as tools:
            @tools.atomic
            def send(db, item):
                db.execute("CREATE TABLE IF NOT EXISTS sent(item TEXT)")
                db.execute("INSERT INTO sent VALUES (?)", (item,))
                return {"committed": True}
            if sync:
                sync.wait()
            try:
                send(item)
                return True
            except Blocked:
                return False

    def test_reject_broadening_and_unsupported_conditions(self):
        bad = [dict(allow=["new"]), dict(allow=["send"]), dict(CHILD, review="required")]
        for extra in ({"max":3}, {"equals":"C"}, {"path":"args.other"}, {"equals":"$var"},
                      {"axis":"autonomy"}, {"if":"untrusted"}, {"max":True}):
            bad.append(dict(CHILD, rules=[dict(CHILD["rules"][0], **extra)]))
        for doc in bad:
            with self.subTest(doc=doc), self.assertRaises(ValueError):
                Authority.delegate(self.db,"main","new",doc)
        with self.assertRaises(ValueError):
            Authority.delegate(self.db,"job","new",PARENT)

    def test_counter_remapping_and_chain(self):
        grand = Authority.delegate(self.db,"job","leaf",CHILD)
        self.assertTrue(self.spend(self.owner,"owner",PARENT,"B"))
        self.assertFalse(self.spend(grand,"denied",item="B"))
        self.assertTrue(self.spend(grand,"first"))
        self.assertFalse(self.spend(self.child,"over"))
        self.assertEqual(self.owner.snapshot(load(PARENT)[2])[1], {"r2.max": 2})
        self.assertEqual(self.child.snapshot(load(CHILD)[2])[1], {"r1.max": 1})
        with guard(self.folder/"inspect.jsonl", contract=CHILD, authority=grand) as tools:
            self.assertEqual(Session(tools).active_tools(), ())

    def test_concurrent_siblings(self):
        jobs = [Authority.delegate(self.db, "main", str(i), CHILD) for i in range(6)]
        sync = Barrier(len(jobs))
        with ThreadPoolExecutor(len(jobs)) as pool:
            results = list(pool.map(lambda a:self.spend(a,a.task,sync=sync),jobs))
        self.assertEqual(sum(results), 2)
        with closing(self.owner.connect()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM sent").fetchone()[0], 2)

    def test_rollback_and_admin_tables(self):
        with guard(self.folder/"test.jsonl", contract=CHILD, authority=self.child) as tools:
            @tools.atomic
            def send(db, item):
                db.execute("DELETE FROM inspector_delegations")
            with self.assertRaises(sqlite3.DatabaseError):
                send("A")
        self.assertEqual(self.child.parent, "main")
        self.assertEqual(self.owner.snapshot(load(PARENT)[2])[1], {})

    def test_stop_descendants_only(self):
        leaf = Authority.delegate(self.db, "job", "leaf", CHILD)
        sibling = Authority.delegate(self.db, "main", "other", CHILD)
        self.assertTrue(self.child.stop())
        self.assertFalse(self.spend(leaf,"denied"))
        self.assertTrue(self.spend(sibling,"allowed"))
        with self.assertRaises(ValueError):
            Authority.delegate(self.db,"leaf","late",CHILD)
        self.owner.stop("takeover")
        with guard(self.folder/"stop.jsonl",contract=CHILD,authority=leaf) as tools:
            hand = Session(tools).infer(lambda _: self.fail("post-stop inference"))
            self.assertEqual((hand.parent_task, hand.reason), ("job","revoked"))
        self.assertEqual(sibling.snapshot(load(CHILD)[2])[0], "takeover")

    def test_legacy(self):
        old = Authority.issue(self.folder/"old.db","old",PARENT)
        with old.transaction() as db:
            db.execute("DROP TABLE inspector_delegations")
        self.assertEqual(old.snapshot(load(PARENT)[2])[0],"active")
        with self.assertRaises(ValueError):
            Authority.delegate(old.db,"old","new",CHILD,parent_contract=CHILD)
        new = Authority.delegate(old.db,"old","new",CHILD,parent_contract=PARENT)
        self.assertTrue(self.spend(new,"legacy"))
        self.assertEqual(old.snapshot(load(PARENT)[2])[1],{"r2.max":1})

    def pending(self, auth, policy, tool):
        with guard(self.folder/(auth.task+".jsonl"),contract=policy,authority=auth) as tools:
            session = Session(tools)
            monitor = Monitor(session,"test")
            async def send(_):
                return {"accepted":True}
            with self.assertRaises(Blocked):
                asyncio.run(tools.invoke(session,tool,{"item":"A"},send))
            monitor.emit("end")
        return auth.holds()[0]

    def test_pending_barrier_and_release(self):
        hold = self.pending(self.child, CHILD, "send")
        sibling = Authority.delegate(self.db,"main","other",CHILD)
        self.assertFalse(self.spend(sibling,"wait"))
        self.assertFalse(self.spend(self.owner,"blocked",PARENT))
        self.assertEqual(self.owner.snapshot(load(PARENT)[2])[1]["r2.max"],1)
        self.assertEqual(self.child.reconcile(hold.ticket,lambda _:None),"pending")
        self.assertEqual(self.child.reconcile(hold.ticket,lambda h:Receipt(
            h.ticket,"not_applied","proof",True,True)), "released")
        self.assertEqual(self.owner.snapshot(load(PARENT)[2])[1]["r2.max"],0)
        self.assertTrue(self.spend(sibling,"now"))

    def test_parent_console_can_close_only_subtree(self):
        root_ticket = self.pending(self.owner, PARENT, "log")
        child_ticket = self.pending(self.child, CHILD, "send")
        outsider = Authority.issue(self.db, "outsider", CHILD)
        receipts = self.folder/"receipts.db"
        ui = LiveConsole(self.db, "main", "desk", receipts)

        def act(action, ticket="", target="main"):
            return ui.dispatch(dict(action=action, target=target, ticket=ticket,
                                    revision=ui.state()["revision"]))["result"]

        self.assertEqual([t["pending"] for t in ui.state()["tree"]], [1, 1])
        with self.assertRaises(ValueError):
            act("revoked", target=outsider.task)
        act("takeover")
        self.assertEqual([t["status"] for t in ui.state()["tree"]], ["takeover"]*2)
        self.assertEqual(outsider.snapshot(load(CHILD)[2])[0], "active")
        for h, decision, expected in ((root_ticket,"applied","consumed"),
                                      (child_ticket,"not_applied","closed_unapplied")):
            self.assertEqual(act("inspect",h.ticket),"pending")
            publish_receipt(receipts,h,Receipt(h.ticket,decision,"proof-"+h.task,True,True))
            self.assertEqual(act("inspect",h.ticket),"verified")
            self.assertEqual(act("close",h.ticket),expected)
            with self.assertRaises(ValueError):
                act("close",h.ticket)
        self.assertEqual(self.owner.snapshot(load(PARENT)[2])[1], {"r1.max":1, "r2.max":1})
        self.assertFalse(self.spend(self.child,"closed"))
