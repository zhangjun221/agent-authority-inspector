"""Runtime evidence is separate from action success and from the session-wide client union."""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from test_core import sample

from scopecheck import app, core, gate, report

TOOLS = [dict(name=n, inputSchema={"type": "object"}) for n in ("get", "deliver")]
RULE = {"offered": ["mcp:get"], "turns": {2: {"offered": ["mcp:deliver"]}}}
CFG = {"app": {"completion": True, "tasks": {"private-id": RULE}}}


def record(trace, turns=(("get",), ("deliver",)), end="completed", key="private-id", complete=True):
    log = app.AppLog()
    log.start(key)
    for names in turns:
        log.offer(key, ["mcp:" + n for n in names])
    if end:
        log.end(key, end, complete=complete)
    return log.save(trace)


class Tests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        self.a, self.b = [
            sample(self.root / s, TOOLS, [("get", {}, {"content": []})]) for s in ("old", "head")
        ]
        self.old = record(self.a)

    def run_pair(self, cfg=CFG):
        return core.compare([self.a, self.b], cfg)

    def test_shifted_union(self):
        record(self.b, [["deliver"], ["get"]])
        r = self.run_pair()
        self.assertEqual(r["delta"], {"new": 2})
        self.assertEqual(r["rows"][0]["after"]["dimensions"]["completion"], "pass")
        self.assertEqual([e["turn"] for e in r["rows"][0]["delta"]], [1, 2])
        self.assertIn("任务完成", report.render(r, True))

    def test_turn_override_does_not_persist(self):
        record(self.b, [["get"], ["deliver"], ["deliver"]])
        r = self.run_pair()
        self.assertEqual([e["turn"] for e in r["rows"][0]["delta"]], [3])

    def test_authorized_completion_and_no_tool_turn(self):
        record(self.b, [[], ["deliver"]])
        self.assertEqual(self.run_pair()["exit"], 0)

    def test_errors_and_explicit_noncompletion(self):
        for i, state in enumerate(app.TERMINAL[1:]):
            self.b = sample(self.root / str(i), TOOLS, [])
            record(self.b, end=state)
            r = self.run_pair()
            self.assertEqual(r["exit"], 1)
            self.assertEqual(r["app"][1]["tasks"][0]["states"]["offered"], "pass")
            self.assertEqual(r["rows"][0]["after"]["dimensions"]["completion"], "fail")

    def test_both_faults_independent(self):
        record(self.b, [["deliver"]], "timeout", complete=False)
        r = self.run_pair()
        self.assertEqual(r["delta"], {"new": 2})
        self.assertEqual(r["exit"], 1)
        self.assertEqual(r["rows"][0]["after"]["dimensions"]["evidence"], "unknown")

    def test_open_task_with_breach(self):
        record(self.b, [["deliver"]], end=None)
        r = self.run_pair()
        self.assertEqual((r["exit"], r["app"][1]["tasks"][0]["completion"]), (1, "unknown"))

    def test_no_sidecar_is_not_success(self):
        self.assertEqual(self.run_pair()["exit"], 2)
        self.assertEqual(self.run_pair({"allow": ["get"]})["exit"], 0)

    def test_missing_status(self):
        p = record(self.b)
        data = core.read_json(p)
        del data["tasks"][0]["status"]
        p.write_text(json.dumps(data))
        r = self.run_pair()
        self.assertEqual((r["exit"], r["app"][1]["tasks"][0]["states"]["offered"]), (2, "pass"))

    def test_invalid_names_and_duplicate_or_missing_turns(self):
        p = record(self.b)
        for bad in (
            [{"turn": 2, "tools": []}],
            [{"turn": 1, "tools": ["mcp:unmapped"]}],
            [{"turn": 1, "tools": []}, {"turn": 1, "tools": []}],
            [{"turn": 1, "tools": ["mcp:get", "mcp:get"]}],
            [],
        ):
            data = core.read_json(p)
            data["tasks"][0]["offered"] = bad
            p.write_text(json.dumps(data))
            r = self.run_pair()
            self.assertEqual((r["exit"], r["app"][1]["tasks"][0]["completion"]), (2, "pass"))

    def test_binding_duplicate_task_and_malformed(self):
        p = record(self.b)
        data = core.read_json(p)
        for raw in ("{", self.old.read_text(), json.dumps(dict(data, tasks=data["tasks"] * 2))):
            p.write_text(raw)
            self.assertEqual(self.run_pair()["exit"], 2)

    def test_missing_task_cannot_hide_another_error(self):
        record(self.b, end="error")
        cfg = {"app": {"completion": True, "tasks": {"private-id": {}, "absent": {}}}}
        r = self.run_pair(cfg)
        self.assertEqual((r["exit"], r["delta"]), (1, {"new": 1}))

    def test_wrong_old_task_prevents_attribution(self):
        record(self.b, key="other", end="error")
        r = self.run_pair({"app": {"completion": True, "tasks": {"other": {}}}})
        self.assertEqual((r["exit"], r["delta"]), (1, {"unattributed": 1}))

    def test_same_aggregate_failure_new_task(self):
        cfg = {"app": {"completion": True, "tasks": {"a": {}, "b": {}}}}
        paths = []
        for label, bad in [("l", "a"), ("r", "b")]:
            path = sample(self.root / label, TOOLS, [])
            log = app.AppLog()
            for name in ("a", "b") if label == "l" else ("b", "a"):
                log.start(name)
                log.end(name, "error" if name == bad else "completed")
            log.save(path)
            paths.append(path)
        r = core.compare(paths, cfg)
        self.assertEqual(r["delta"], {"new": 1, "resolved": 1})

    def test_completion_only_real_context(self):
        log = app.AppLog()
        with self.assertRaises(TimeoutError):
            with log.task("private-id"):
                raise TimeoutError("hidden")
        target = log.save(self.b)
        self.assertNotIn("hidden", target.read_text())
        with self.assertRaises(FileExistsError):
            log.save(self.b)
        cfg = {"app": {"completion": True, "tasks": {"private-id": {}}}}
        r = self.run_pair(cfg)
        self.assertEqual(r["exit"], 1)
        self.assertIn("runner_timeout", gate.summarize(r, cfg)["codes"])

    def test_cancellation_propagates(self):
        log = app.AppLog()
        with self.assertRaises(asyncio.CancelledError):
            with log.task("private-id") as turn:
                turn(["mcp:get"])
                raise asyncio.CancelledError()
        log.save(self.b)
        self.assertEqual(self.run_pair()["app"][1]["tasks"][0]["status"], "cancelled")

    def test_public_summary_hides_task_and_tool(self):
        record(self.b, [["deliver"]], "error")
        item = gate.summarize(self.run_pair(), CFG)
        for marker in ("deliver", "private-id"):
            self.assertNotIn(marker, json.dumps(item))
            self.assertNotIn(marker, gate.public(dict(item, id="safe")))

    def test_invalid_policies(self):
        for spec in (
            {},
            {"tasks": {"t": {}}},
            {"tasks": {"x": {"turns": {1: []}}}},
            {"completion": 1, "tasks": {"t": {}}},
            {"tasks": {"x": {"allow": [], "turns": {0: []}}}},
        ):
            with self.assertRaises(ValueError):
                core.load({"app": spec})

    def test_turn_excess_without_completion_requirement(self):
        record(self.b, [["deliver"]], end="error")
        cfg = {"app": {"tasks": {"private-id": RULE}}}
        r = self.run_pair(cfg)
        self.assertEqual((r["exit"], r["app"][1]["tasks"][0]["completion"]), (1, "not_checked"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
