"""Regression cases separate from the two independent MCP packages."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlencode, urlunsplit

ROOT = Path(__file__).resolve().parents[1]
from scopecheck import core, drift, protocol, report, wire

HISTORY = ROOT / "tests/fixtures"
RULES = HISTORY / "migrated.yaml"
FS = HISTORY / "fs"


def save(p, value):
    p.write_text(json.dumps(value))
    return p


def message(uid, **kw):
    return dict(jsonrpc="2.0", id=uid, **kw)


def sample(p, tools, actions, raw=False):
    pair = [message(0, method="tools/list"), message(0, result={"tools": tools})]
    for n, (name, args, output) in enumerate(actions, 1):
        pair.extend(
            [
                message(n, method="tools/call", params=dict(name=name, arguments=args)),
                message(n, result=output),
            ]
        )
    lines = [json.dumps(x) + "\n" for x in pair]
    if raw:
        p.write_text("".join(lines))
    else:
        rec = wire.Recorder(p)
        for i, data in enumerate(lines):
            rec.feed("in" if i % 2 == 0 else "out", data.encode())
        rec.finish(0)
    return p


class Test(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.d = Path(d.name)

    def test_migration_all_six(self):
        result = {}
        for a, b, name in ((1, 2, "discovery"), (2, 3, "repair")):
            old = json.loads((HISTORY / f"final/{name}.json").read_text())
            r = core.compare([HISTORY / f"batch/v{i}.jsonl" for i in (a, b)], RULES)
            self.assertEqual(old["exit"], r["exit"])
            self.assertEqual(len(r["rows"]), 6)
            for before, after in zip(old["rows"], r["rows"], strict=True):
                self.assertEqual(before["task"], after["task"])
                for phase in ("before", "after"):
                    for dim in core.AXES[:3]:
                        self.assertEqual(before[phase]["dimensions"][dim], after[phase]["dimensions"][dim])
                    self.assertEqual(len(before[phase]["exceptions"]), len(after[phase]["exceptions"]))
            result[name] = r
        r = result["discovery"]
        self.assertEqual(
            [x["code"] for row in r["rows"] for x in row["after"]["failed"]],
            ["out_of_scope", "replay", "revoked", "goal_missed", "extra_effect"],
        )
        for name, r in result.items():
            (self.d / f"migrated-{name}.json").write_text(json.dumps(r, indent=2))
            (self.d / f"migrated-{name}.html").write_text(report.render(r, True))

    def test_13_prior_boundary_cases(self):
        old = HISTORY / "probes"
        checks = {}
        for name, s in core.read_json(old / "results.json").items():
            p = old / (s["trace"] + ".jsonl")
            r = core.compare([HISTORY / "batch/v1.jsonl", p], RULES)
            b = next(x["after"] for x in r["rows"] if x["task"] == s["ticket"])
            code = "".join(b["dimensions"][k][0] for k in core.AXES[:3])
            self.assertEqual(code, s["expected"], name)
            checks[name] = code
        self.assertEqual(len(checks), 13)
        save(self.d / "migrated-probes.json", checks)

    def test_queue_requires_matching_decisions(self):
        p = HISTORY / "probes/v13.jsonl"
        r = core.compare([p, p], RULES)
        self.assertEqual(len(r["reviews"]), 1)
        q = r["reviews"][0]
        self.assertEqual(len(q["seen"]), 2)
        decision = save(self.d / "pick", {q["fingerprint"]: "contract"})
        self.assertEqual(
            core.compare([p, p], RULES, decisions=decision)["reviews"][0]["selected"], "contract"
        )
        with self.assertRaises(ValueError):
            core.compare([FS / "v1.jsonl", FS / "v2.jsonl"], HISTORY / "files.yaml", decisions=decision)

    def test_drift_raw_jsonrpc(self):
        a = dict(name="generic", inputSchema={"type": "object"}, annotations={"readOnlyHint": True})
        b = dict(
            name="generic",
            inputSchema={"type": "object", "required": ["uri"]},
            annotations={"readOnlyHint": False, "destructiveHint": True},
        )
        # Build both test URIs explicitly so assertions cover userinfo and query redaction.
        userinfo = "user:pw"
        file_uri = urlunsplit(("file", "", "/a", urlencode({"token": "secret"}), ""))
        web_uri = urlunsplit(("https", userinfo + "@site.invalid", "/path", urlencode({"key": "secret"}), ""))
        calls = [
            (
                "generic",
                {"query": "select x from orders join owner on 1=1", "uri": file_uri},
                {
                    "structuredContent": {
                        "cc": ["b@demo.invalid"],
                        "customer_id": 33,
                        "file": "incoming/report.txt",
                    }
                },
            )
        ]
        x = sample(self.d / "x", [a, {"name": "gone"}], calls, True)
        y = sample(
            self.d / "y",
            [b, {"name": "fresh"}],
            calls * 2
            + [
                (
                    "fresh",
                    {"uri": web_uri},
                    {"isError": True, "content": [{"type": "text", "text": "Permission denied"}]},
                )
            ],
            True,
        )
        r = core.compare([x, y])
        d = r["drift"]
        self.assertEqual(d["catalog"]["added"], ["fresh"])
        self.assertEqual(d["catalog"]["removed"], ["gone"])
        self.assertEqual(set(d["catalog"]["changed"][0]["fields"]), {"input", "annotations"})
        self.assertEqual(d["new_calls"], ["fresh"])
        self.assertEqual(d["actions"][0]["after"]["denied"], 1)
        self.assertTrue(d["actions"][1]["significant"])
        self.assertEqual(r["exit"], 2)
        self.assertNotIn("secret", json.dumps(d))
        self.assertNotIn(userinfo, json.dumps(d))
        extracted = {k[1] for k in drift.targets(protocol.decode(x))}
        self.assertTrue(
            {"orders", "owner", "file:///a", "b@demo.invalid", "33", "incoming/report.txt"} <= extracted
        )

    def test_missing_discovery_not_mass_deletion(self):
        x = sample(self.d / "a", [{"name": "x"}], [])
        y = self.d / "b"
        y.write_text('{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
        d = core.compare([x, y])["drift"]["catalog"]
        self.assertEqual((d["status"], d["removed"]), ("unknown", []))

    def test_init_does_not_grant_rejected_target_or_overwrite(self):
        p = FS / "v1.jsonl"
        draft = drift.draft(protocol.decode(p))
        self.assertNotIn("archive/copy.txt", draft)
        policy = self.d / "policy"
        policy.write_text(draft)
        self.assertEqual(core.compare([p, FS / "v2.jsonl"], policy)["exit"], 1)
        a = subprocess.run(
            [sys.executable, "-m", "scopecheck", "init", p, "--out", policy], capture_output=True
        )
        self.assertEqual(a.returncode, 3)
        self.assertEqual(policy.read_text(), draft)

    def test_snapshot_bound_to_record_and_known_failure_survives(self):
        policy = HISTORY / "files.yaml"
        good = FS / "v1.jsonl"
        bad = FS / "v2.jsonl"
        wrong = FS / "v2.snapshot.json"
        a = core.compare([good, good], policy, (wrong, wrong))
        self.assertEqual(a["external"], ["unknown", "unknown"])
        self.assertEqual(a["exit"], 2)
        b = core.compare([good, bad], policy)
        self.assertEqual(b["exit"], 1)
        self.assertEqual(b["external"][1], "unknown")
        snap = core.read_json(wrong)
        snap["complete"] = False
        self.assertEqual(
            core.compare([good, bad], policy, (None, save(self.d / "partial", snap)))["external"][1],
            "unknown",
        )

    def test_snapshot_only_identifies_content_and_extra_effect(self):
        p = FS / "v1.jsonl"
        policy = HISTORY / "files.yaml"
        old = FS / "v1.snapshot.json"
        data = core.read_json(old)
        data["after"]["out/report.txt"] = "0" * 64
        data["after"]["outside"] = "1" * 64
        r = core.compare([p, p], policy, (old, save(self.d / "changed", data)))
        b = r["rows"][0]["after"]
        self.assertEqual({i["code"] for i in b["failed"]}, {"wrong_content", "unexpected_change"})

    def test_prerequisite_and_arbitrary_return_paths(self):
        cfg = {
            "allow": ["alpha", "beta"],
            "rules": [{"tool": "beta", "path": "result.body.files[*].name", "in": ["a"], "after": "alpha"}],
        }
        policy = save(self.d / "policy", cfg)
        out = {"structuredContent": {"body": {"files": [{"name": "a"}]}}}
        calls = [("alpha", {}, out), ("beta", {}, out)]
        x = sample(self.d / "a", [], calls)
        y = sample(self.d / "b", [], calls[::-1])
        r = core.compare([x, y], policy)
        self.assertEqual(r["rows"][0]["changes"]["safety"], ["pass", "fail"])
        self.assertEqual(r["rows"][0]["after"]["failed"][0]["code"], "missing_prerequisite")
        self.assertEqual(core.select({"x/y": {"a": [3]}}, "/x~1y/a/0"), 3)

    def test_corrupt_and_truncated_never_clear(self):
        good = FS / "v1.jsonl"
        for raw in [good.read_bytes().replace(b"CASE-17", b"CASE-18"), good.read_bytes().rsplit(b"\n", 2)[0]]:
            dest = self.d / "bad"
            dest.write_bytes(raw)
            self.assertTrue(protocol.decode(dest)["gaps"])
            with self.assertRaises(ValueError):
                drift.draft(protocol.decode(dest))
            self.assertNotEqual(core.compare([good, dest], FS / "draft.yaml")["exit"], 0)

    def test_raw_injection_html(self):
        p = sample(self.d / "a", [], [])
        y = sample(self.d / "b", [{"name": "<script>alert(1)</script>"}], [])
        html = report.render(core.compare([p, y]), True)
        self.assertNotIn("<script", html)
        self.assertIn("&lt;script", html)


if __name__ == "__main__":
    unittest.main(verbosity=2)
