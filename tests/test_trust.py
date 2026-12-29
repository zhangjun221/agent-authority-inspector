"""Contract trust, per-finding deltas and client-side evidence, all on synthetic events."""

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from test_core import sample

from scopecheck import app, core, gate

READ = {"allow": ["get"], "rules": [{"tool": "get", "path": "args.id", "in": ["a"], "min": 1}]}
BOTH = {**READ, "app": {"session": ["mcp:get"]}}
TOOLS = [dict(name=t, inputSchema={"type": "object"}) for t in ("get", "give", "other")]


def session(trace, names, complete):
    log = app.AppLog()
    log.start("t")
    log.offer("t", ["mcp:" + n for n in names])
    log.end("t", "completed", complete=complete)
    return log.save(trace)


class Trust(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.a = self.trace("base", "a")
        self.b = self.trace("head", "a")

    def trace(self, name, *ids):
        return sample(self.root / name, TOOLS, [("get", {"id": i}, {"content": []}) for i in ids])

    def test_replaced_target_and_added_duplicate(self):
        a = self.trace("old", "b", "x")
        b = self.trace("new", "a", "b", "b", "c")
        r = core.compare([a, b], READ)
        self.assertEqual(r["delta"], dict(new=2, existing=1, resolved=1))
        self.assertEqual(gate.summarize(r, READ)["counts"]["safety_regressed"], 1)

    def test_extra_occurrence_quota(self):
        r = core.compare(
            [self.trace("x", 1, 2), self.trace("y", 1, 2, 3)], {"rules": [dict(tool="get", max=1)]}
        )
        self.assertEqual(r["delta"], dict(new=1, existing=1))

    def test_missing_old_does_not_claim_new(self):
        r = core.compare([None, self.trace("bad", "b")], READ)
        self.assertEqual((r["exit"], r["delta"]), (1, {"unattributed": 1}))

    def test_missing_candidate_does_not_claim_restored(self):
        r = core.compare([self.trace("bad", "b"), None], READ)
        self.assertEqual((r["exit"], r["delta"]), (2, {"unconfirmed": 1}))

    def test_pin_good_bad_and_unparseable(self):
        h = hashlib.sha256(self.a.read_bytes()).hexdigest()
        self.assertEqual(core.compare([self.a, self.b], READ, pin=h)["baseline"]["pin"], "match")
        self.assertEqual(core.compare([self.a, self.b], READ, pin="0" * 64)["exit"], 2)
        r = core.compare([self.a, self.trace("wrong", "out")], READ, pin="0" * 64)
        self.assertEqual((r["exit"], r["delta"]), (1, {"unattributed": 1}))
        with self.assertRaises(ValueError):
            core.compare([self.a, self.b], READ, pin="not-a-hash")

    def test_observation_is_optional(self):
        self.assertEqual("app" in core.compare([self.a, self.b], READ), False)
        self.assertEqual(core.compare([self.a, self.b], BOTH)["exit"], 2)
        session(self.b, ["give", "get"], complete=True)
        self.assertEqual(core.compare([self.a, self.b], READ)["exit"], 0)
        self.assertEqual(core.compare([self.a, self.b], BOTH)["delta"], {"unattributed": 1})

    def test_dormant_and_public_projection(self):
        session(self.a, ["get"], complete=True)
        session(self.b, ["give", "get"], complete=True)
        r = core.compare([self.a, self.b], BOTH)
        self.assertEqual(r["delta"], {"new": 1})
        self.assertEqual(r["app"][1]["session"]["unused_excess"], ["mcp:give"])
        self.assertNotIn("give", json.dumps(gate.summarize(r, BOTH)))
        self.assertEqual(core.compare([self.b, self.a], BOTH)["delta"], {"resolved": 1})

    def test_missing_client_does_not_erase_action(self):
        r = core.compare([self.a, self.trace("x", "other")], BOTH)
        self.assertEqual((r["exit"], r["delta"]), (1, {"new": 1}))
        self.assertEqual(r["rows"][0]["after"]["dimensions"]["evidence"], "unknown")

    def test_other_gap_does_not_erase_exposure(self):
        for p, names in [(self.a, ["get"]), (self.b, ["give", "get"])]:
            session(p, names, complete=True)
        r = core.compare([self.a, self.b], {**BOTH, "snapshot": {"kind": "fs", "allow": []}})
        self.assertEqual((r["exit"], r["delta"]), (1, dict(new=1)))

    def test_partial_malformed_and_wrong_binding(self):
        session(self.a, ["get"], complete=True)
        p = session(self.b, ["get"], complete=False)
        data = core.read_json(p)

        def bad(tools):
            return dict(
                data,
                tasks=[dict(data["tasks"][0], complete=["offered"], offered=[dict(turn=1, tools=tools)])],
            )

        for obj in (
            data,
            {},
            bad(["mcp:get", "mcp:get"]),
            bad(["mcp:missing"]),
            dict(data, trace_sha256="0" * 64),
        ):
            p.write_text(json.dumps(obj))
            self.assertEqual(core.compare([self.a, self.b], BOTH)["exit"], 2)
        p.write_text("{")
        self.assertEqual(core.compare([self.a, self.b], BOTH)["exit"], 2)

    def test_unavailable_client_cannot_claim_remediation(self):
        session(self.a, ["give", "get"], complete=True)
        r = core.compare([self.a, self.b], BOTH)
        self.assertEqual((r["exit"], r["delta"]), (2, {"unconfirmed": 1}))

    def test_fail_closed_on_invalid_contract(self):
        for obj in (
            {"app": {}},
            {"app": {"session": ["mcp:x", "mcp:x"]}},
            {"app": {"session": "get"}},
            {**READ, "review": True},
            {},
        ):
            with self.assertRaises(ValueError):
                core.compare([self.a, self.b], obj)

    def test_draft_never_silently_approved(self):
        policy = self.root / "draft.yaml"
        init = subprocess.run(
            [sys.executable, "-m", "scopecheck", "init", self.a, "--out", policy], capture_output=True
        )
        self.assertEqual(init.returncode, 0)
        self.assertEqual(core.compare([self.a, self.b], policy)["exit"], 2)
        approved = {**core.load(policy), "review": "approved"}
        self.assertEqual(core.compare([self.a, self.b], approved)["exit"], 0)
        self.assertEqual(core.compare([self.a, self.trace("c", "z")], policy)["exit"], 1)

    def test_corrupt_old_with_same_finding(self):
        bad = self.trace("before", "x")
        bad.write_bytes(bad.read_bytes().rsplit(b"\n", 2)[0])
        r = core.compare([bad, self.trace("after", "x")], READ)
        self.assertEqual((r["exit"], r["delta"]), (1, dict(unattributed=1)))

    def test_client_tool_order_and_empty(self):
        for p in (self.a, self.b):
            session(p, [], complete=True)
        r = core.compare([self.a, self.b], BOTH)
        self.assertEqual(r["app"][1]["session"]["called_unadvertised"], ["mcp:get"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
