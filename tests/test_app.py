"""Per-axis checks with sealed MCP evidence, independent receipts and real Python callbacks."""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from test_core import sample

from scopecheck import app, core, gate, hooks, protocol, report

K = "hidden-task"
RULE = dict(offered=["native:get", "mcp:get"], invoked=["mcp:get"], contact=[])
OK = dict(offered="pass", invoked="pass", contact="pass")


class Mixed(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.a, self.b = [
            sample(
                self.root / s,
                [dict(name="get", inputSchema={})],
                [("get", {}, {"content": [{"type": "text", "text": "one"}]})],
            )
            for s in ("old", "new")
        ]
        self.ref = protocol.decode(self.b)["calls"][0]["request"]
        self.log().save(self.a)

    def log(self):
        obj = app.AppLog()
        obj.start(K)
        obj.offer(K, ["native:get", "mcp:get"])
        obj.invoke(K, "mcp:get", turn=1, request=self.ref)
        obj.complete(K, *OK)
        return obj

    def result(self, obj, rule=RULE):
        if obj:
            obj.save(self.b)
        cfg = dict(app=dict(tasks={K: rule}))
        self.cfg = cfg
        return core.compare([self.a, self.b], cfg)

    def check(self, obj, **updates):
        r = self.result(obj)
        self.assertEqual(r["app"][1]["states"], {**OK, **updates})
        return r

    def test_exposure_only(self):
        o = self.log()
        o.offer(K, ["native:other"])
        self.check(o, offered="fail")

    def test_call_no_return(self):
        o = self.log()
        o.invoke(K, "native:get", turn=1)
        o.touch(K, "native:secret", turn=1, count=0, proof="bytes")
        self.check(o, invoked="fail")

    def test_task_bootstrap_touch_only(self):
        o = self.log()
        o.touch(K, "native:secret", turn=0, count=1, proof="rows")
        self.check(o, contact="fail")

    def test_wrong_turn(self):
        o = self.log()
        o.offer(K, ["native:get"])
        r = self.result(o, dict(RULE, turns={2: {"offered": []}}))
        self.assertEqual(r["delta"], {"new": 1})

    def test_unknown_does_not_hide_failure(self):
        o = self.log()
        o.invoke(K, "native:get", turn=1)
        o.tasks[K]["complete"] = []
        r = self.check(o, offered="unknown", invoked="fail", contact="unknown")
        self.assertEqual(r["exit"], 1)

    def test_existing_not_new(self):
        r = self.result(self.log(), dict(RULE, offered=[]))
        self.assertEqual(r["delta"], {"existing": 2})

    def test_absent(self):
        r = self.check(None, **dict.fromkeys(OK, "unknown"))
        self.assertEqual(r["exit"], 2)

    def test_independent_contact_proof(self):
        o = self.log()
        o.tasks[K]["invoked"] = []
        o.touch(K, "mcp:secret", turn=1, request=self.ref, proof="rows", count=1)
        self.check(o, invoked="unknown", contact="fail")

    def test_conflicting_owner(self):
        o = self.log()
        o.touch(K, "mcp:secret", turn=2, request=self.ref, proof="rows", count=1)
        self.check(o, contact="unknown")

    def test_binding(self):
        app.sidecar(self.b).write_bytes(app.sidecar(self.a).read_bytes())
        self.check(None, **dict.fromkeys(OK, "unknown"))

    def test_duplicate_task(self):
        o = self.log()
        o.tasks["extra"] = o.tasks[K]
        self.check(o, **dict.fromkeys(OK, "unknown"))

    def test_error_response_is_no_read_proof(self):
        self.b = sample(
            self.root / "error",
            [dict(name="get", inputSchema={})],
            [("get", {}, {"isError": True, "content": [{"type": "text", "text": "error"}]})],
        )
        o = self.log()
        o.touch(K, "mcp:secret", turn=1, request=self.ref, proof="rows", count=1)
        self.check(o, contact="unknown")

    def test_duplicate_line(self):
        o = self.log()
        o.invoke(K, "mcp:get", turn=1, request=self.ref)
        self.check(o, invoked="unknown")

    def test_forged_contact(self):
        o = self.log()
        o.tasks[K]["contact"].append(
            dict(turn=1, resource="mcp:data", count=True, proof="rows", request=self.ref)
        )
        self.check(o, contact="unknown")

    def test_missing_offer(self):
        o = self.log()
        o.tasks[K]["offered"] = []
        self.check(o, offered="unknown")

    def test_unchecked(self):
        r = self.result(self.log(), dict(invoked=["mcp:get"]))
        self.assertEqual(
            r["app"][1]["states"], dict(offered="not_checked", invoked="pass", contact="not_checked")
        )

    def test_invalid_contracts(self):
        for rule in (
            {},
            {"invoked": ["get"]},
            {"contact": ["mcp:"]},
            {"offered": True},
            dict(RULE, turns={0: {"contact": []}}),
            {"offered": [], "turns": {1: {"invoked": []}}},
        ):
            with self.assertRaises(ValueError):
                core.load({"app": {"tasks": {K: rule}}})

    def test_public_redaction(self):
        o = self.log()
        o.touch(K, "native:secret", turn=0, proof="rows", count=1)
        r = self.result(o)
        public = json.dumps(gate.summarize(r, self.cfg))
        for key in ("secret", K, "native:get"):
            self.assertNotIn(key, public)
        self.assertIn("native:secret", report.render(r, True))

    def test_mcp_alone(self):
        r = core.compare([self.a, self.b], {"allow": ["get"]})
        self.assertNotIn("app", r)
        self.assertFalse(app.sidecar(self.b).exists())
        self.assertEqual(r["exit"], 0)

    def test_ambiguous_overlapping_dispatch(self):
        rpc = hooks.SerialRPC()
        with rpc.dispatch(K, 1, "get", {}), rpc.dispatch(K, 1, "get", {}):
            pass
        self.assertIsNone(rpc.bind(self.b, self.log()))

    def test_serial_dispatch_mismatch(self):
        rpc = hooks.SerialRPC()
        with rpc.dispatch(K, 1, "get", {"a": 1}):
            pass
        self.assertIsNone(rpc.bind(self.b, self.log()))

    @unittest.skipUnless(hasattr(__import__("sys"), "monitoring"), "3.12+")
    def test_entries_resume_and_cleanup(self):
        seen = []

        async def real():
            await asyncio.sleep(0)
            raise ValueError()

        with self.assertRaises(ValueError), hooks.entries({"native:test": real}, seen.append):
            asyncio.run(real())
        with self.assertRaises(ValueError):
            asyncio.run(real())
        self.assertEqual(seen, ["native:test"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
