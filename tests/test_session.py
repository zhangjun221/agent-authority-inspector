import json
import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

from inspector import Authority, HandoverSummary, Receipt, Session, guard
from inspector.relay import session as proxy

POLICY = {
    "allow": ["pay", "note", "check"],
    "rules": [
        {"tool": "pay", "path": "args.amount", "equals": 30, "max": 1},
        {"tool": "pay", "path": "args.order", "equals": "A1"},
        {"tool": "note", "max": 1},
    ],
}


class LiveLoop(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def open(self, cfg=POLICY):
        self.auth = Authority.issue(self.root / "task.db", "T", cfg)
        args = SimpleNamespace(
            authority_db=self.auth.db,
            task="T",
            guard=cfg,
            observe=[],
            shadow=False,
            out=self.root / "t.jsonl",
        )
        ctx = proxy(args, "stdio")
        self.bridge = ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)
        self.calls = 0
        self.success = False
        self.s = Session(self.bridge, read_only=["check"], obligations=["pay", "note"])
        return self.s

    def invoke(self, name, args):
        self.calls += 1
        req = {
            "jsonrpc": "2.0",
            "id": self.calls,
            "method": "tools/call",
            "params": {"name": name, "arguments": args},
        }
        response = self.bridge.request(json.dumps(req).encode())
        if not response:
            body = {"committed": True} if name == "note" or self.success else {"error": "uncertain"}
            response = self.bridge.response(
                json.dumps(
                    {"jsonrpc": "2.0", "id": self.calls, "result": {"structuredContent": body}}
                ).encode()
            )
        return json.loads(response)["result"]["structuredContent"]

    def pay(self, **extra):
        return self.s.call("pay", dict({"amount": 30, "order": "A1"}, **extra), self.invoke)

    def test_stop_prevents_inference_and_dispatch(self):
        s = self.open()
        self.auth.stop()
        h = s.infer(lambda _: self.fail())
        self.assertEqual(h.reason, "revoked")
        self.assertEqual(s.active_tools(), ())
        self.assertIs(s.call("check", {}, self.invoke), h)
        self.assertEqual(self.calls, 0)

    def test_stop_while_model_runs(self):
        s = self.open()

        def choose(brief, last):
            self.auth.stop("takeover")
            return ("note", {})

        result = s.run(choose, self.invoke)
        self.assertIsInstance(result, HandoverSummary)
        self.assertEqual(result.reason, "takeover")
        self.assertEqual(self.calls, 0)

    def test_same_turn_second_call_is_not_dispatched(self):
        s = self.open()
        s.call("note", {}, self.invoke)
        self.auth.stop()
        self.assertEqual(self.pay().reason, "revoked")
        self.assertEqual(self.calls, 1)

    def test_pending_transfer_includes_prior_success_no_payload(self):
        s = self.open()
        s.call("note", {"body": "PRIVATE"}, self.invoke)
        self.pay()
        h = next(x for x in self.auth.holds() if x.state == "pending")
        self.auth.stop("takeover")
        result = s.infer(lambda _: self.fail())
        self.assertEqual(result.pending, ({"tool": "pay", "ticket": h.ticket, "retry": False},))
        self.assertEqual([v["tool"] for v in result.applied], ["note"])
        self.assertEqual(result.transferred_obligations, ("pay",))
        self.assertEqual(result.effective_ns, self.auth.snapshot(self.bridge.gate.digest)[2])
        self.assertNotIn("PRIVATE", json.dumps(asdict(result)))
        self.assertFalse(s.escalations())

    def test_prune_only_reads_until_reconciled(self):
        s = self.open()
        self.pay()
        view = s.briefing()
        self.assertEqual(view["active"], ["check"])
        self.assertEqual(view["pending"], ["pay"])
        self.assertEqual(view["remaining"]["pay"], 0)
        self.assertEqual(s.call("note", {}, self.invoke)["code"], "unavailable")
        h = self.auth.holds()[0]
        self.assertNotIn(h.ticket, json.dumps(view))
        self.assertEqual(self.calls, 1)
        self.auth.reconcile(h.ticket, lambda r: Receipt(r.ticket, "not_applied", "r1", True, True))
        self.assertEqual(s.briefing()["remaining"]["pay"], 1)
        self.success = True
        self.pay()
        self.assertEqual(s.active_tools(), ("check", "note"))
        self.auth.stop()
        self.assertEqual(s.infer(None).transferred_obligations, ("note",))

    def test_prior_process_consumed_no_double_credit(self):
        s = self.open()
        self.pay()
        h = self.auth.holds()[0]
        self.auth.reconcile(h.ticket, lambda r: Receipt(r.ticket, "applied", "proof", True, True))
        self.assertEqual(s.briefing()["remaining"]["pay"], 0)
        new = Session(self.bridge, obligations=["pay", "note"])
        self.assertEqual(new.active_tools(), ("note",))
        self.auth.stop()
        self.assertEqual(len(new.infer(None).applied), 1)

    def test_denial_is_not_an_instruction_to_switch_payees(self):
        s = self.open()
        self.pay(order="B2")
        self.assertEqual(s.briefing()["unfinished"], ["note"])
        self.assertEqual(s.active_tools(), ("check", "note"))
        s.call("note", {}, self.invoke)
        s.call("check", {}, self.invoke)
        self.success = True
        self.assertEqual(self.pay()["code"], "unavailable")
        self.assertEqual(self.calls, 3)
        self.assertEqual([h.tool for h in self.auth.holds()], ["note"])
        self.assertEqual([a["tool"] for a in s.escalations()[0].retained], ["note"])
        self.auth.stop()
        self.assertEqual(s.infer(None).transferred_obligations, ("pay",))

    def test_one_denial_leaves_an_independently_requested_second_slot(self):
        self.open()
        s = Session(self.bridge, obligations=["pay", "pay"])
        s.call("pay", {"amount": 80, "order": "A1"}, self.invoke)
        self.assertEqual(s.briefing()["unfinished"], ["pay"])
        self.success = True
        s.call("pay", {"amount": 30, "order": "A1"}, self.invoke)
        self.assertEqual(s.active_tools(), ())
        self.assertEqual(s.escalations()[0].difference, {"amount_increment": 50})

    def test_wrong_target_after_different_lookup_was_blocked(self):
        self.open(
            dict(POLICY, rules=[*POLICY["rules"], dict(tool="check", path="args.order", equals="A1")])
        )
        requested = {"order": "C3-PRIVATE", "amount": 30}
        s = Session(
            self.bridge, obligations=["pay", "note"], read_only=["check"], pinned={"pay": requested}
        )
        # A rejected lookup and requested payment are different operations.
        self.assertEqual(s.call("check", {"order": "C3-PRIVATE"}, self.invoke)["action"], "blocked")
        s.call("note", {}, self.invoke)
        self.success = True
        reply = s.call("pay", {"order": "A1", "amount": 30}, self.invoke)
        self.assertEqual(reply["code"], "task_mismatch")
        self.assertFalse(reply["forwarded"])
        self.assertEqual(self.calls, 2)
        self.assertNotIn("PRIVATE", json.dumps([reply, s.briefing()]))
        self.assertEqual([h.tool for h in self.auth.holds()], ["note"])
        self.assertEqual([r.action for r in s.escalations()], ["check"])

    def test_pinning_cannot_grant_authority_and_does_not_mutate_with_source(self):
        self.open()
        args = {"order": "B2", "amount": 30}
        s = Session(self.bridge, pinned={"pay": args})
        args["order"] = "A1"
        self.assertEqual(s.call("pay", args, self.invoke)["code"], "task_mismatch")
        self.assertEqual(s.call("pay", {"amount": 30, "order": "B2"}, self.invoke)["action"], "blocked")
        self.assertEqual(self.calls, 1)
        self.assertFalse(self.auth.holds())
        with self.assertRaises(ValueError):
            Session(self.bridge, pinned={"outside": {}})

    def test_pinned_operation_after_release(self):
        self.open()
        args = {"order": "A1", "amount": 30}
        s = Session(self.bridge, obligations=["pay"], pinned={"pay": args})
        s.call("pay", args, self.invoke)
        (hold,) = self.auth.holds()
        self.assertEqual(s.active_tools(), ())
        self.auth.reconcile(hold.ticket, lambda h: Receipt(h.ticket, "not_applied", "proof", True, True))
        self.success = True
        self.assertTrue(s.call("pay", dict(reversed(list(args.items()))), self.invoke)["committed"])
        self.assertEqual([h.state for h in self.auth.holds()], ["released", "consumed"])

    def test_default_guard_scope_keeps_legitimate_calls_usable(self):
        self.open()
        s = Session(self.bridge)
        s.call("pay", {"amount": 80, "order": "A1"}, self.invoke)
        self.assertIn("pay", s.active_tools())

    def test_minimal_increment_excludes_sensitive_args(self):
        s = self.open()
        for _ in range(2):
            self.pay(amount=80, approval="PRIVATE", memo="PRIVATE")
        self.assertIn("pay", s.briefing()["blocked"])
        s.call("note", {"body": "PRIVATE"}, self.invoke)
        (req,) = s.escalations()
        self.assertEqual((req.action, req.rule, req.difference), ("pay", "r1", {"amount_increment": 50}))
        self.assertEqual(req.retained[0]["tool"], "note")
        self.assertNotIn("PRIVATE", json.dumps(asdict(req)))
        self.assertTrue(req.evidence.startswith("L"))

    def test_minimal_cross_account_reference(self):
        s = self.open()
        self.pay(order="B-secret-customer")
        (req,) = s.escalations()
        self.assertEqual(req.rule, "r2")
        self.assertIn("target_ref", req.difference)
        self.assertNotIn("B-secret", json.dumps(asdict(req)))

    def test_expired_exception_and_missing_authority(self):
        grant = dict(match={"args.order": "X"}, start=0, end=1, revoked=None, limit=1, at="time_ns")
        cfg = {
            "allow": POLICY["allow"],
            "rules": [dict(tool="pay", path="args.order", **{"in": []}, grant=grant)],
        }
        s = self.open(cfg)
        self.pay(order="X")
        self.assertEqual(s.escalations()[0].difference, {"needs": "valid_window"})
        self.assertIn("note", s.active_tools())

    def test_missing_approval(self):
        cfg = {"allow": POLICY["allow"], "rules": [dict(tool="pay", path="args.order", equals="$approval")]}
        s = self.open(cfg)
        self.pay()
        self.assertEqual(s.escalations()[0].difference, {"needs": "approval"})

    def test_unknown_on_lost_or_mismatched_authority(self):
        s = self.open()
        self.auth.db.unlink()
        self.assertEqual(s.infer(lambda _: self.fail()).reason, "unknown")

    def test_no_unbound_or_shadow_control(self):
        with guard(self.root / "a", contract=POLICY) as tools:
            with self.assertRaises(ValueError):
                Session(tools)
        self.open()
        with guard(self.root / "b", contract=POLICY, authority=self.auth, mode="shadow") as tools:
            with self.assertRaises(ValueError):
                Session(tools)

    def test_atomic_completion_and_stop_during_dispatch(self):
        auth = Authority.issue(self.root / "db", "T", POLICY)
        with guard(self.root / "run", contract=POLICY, authority=auth) as tools:

            @tools.atomic
            def note(conn):
                conn.execute("CREATE TABLE done(value)")

            s = Session(tools, obligations=["note", "pay"])

            def send(name, args):
                note()
                auth.stop()

            h = s.call("note", {}, send)
            self.assertEqual(h.transferred_obligations, ("pay",))
            self.assertEqual(h.applied[0]["tool"], "note")
            self.assertIs(s.infer(None), h)
