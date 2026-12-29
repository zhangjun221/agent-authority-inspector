"""Self-contained CI tests using only synthetic fixtures in this directory and the standard library plus PyYAML."""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
from test_core import sample

from scopecheck import core, gate
from scopecheck.sqlite_rows import parse_rows


def make(path, rows, tools=None):
    tools = tools if tools is not None else [dict(name="read_query", inputSchema={"type": "object"})]
    return sample(path, tools, [("read_query", {}, {"structuredContent": x}) for x in rows])


class Batch(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.d = Path(d.name)
        self.root = ROOT / "examples/fixtures"
        self.spec = core.read_yaml(ROOT / "examples/suite.yaml")
        self.a = self.d / "a"
        self.b = self.d / "b"
        self.a.mkdir()
        self.b.mkdir()
        self.cfg = self.d / "suite.yaml"

    def ci(self, cases, want=0, a=None, b=None, out="public"):
        self.cfg.write_text(yaml.safe_dump({"version": 1, "cases": cases}))
        p = subprocess.run(
            [
                sys.executable,
                "-m",
                "scopecheck",
                "ci",
                self.cfg,
                "--baseline",
                a or self.a,
                "--candidate",
                b or self.b,
                "--out",
                self.d / out,
            ],
            text=True,
            capture_output=True,
            timeout=15,
        )
        self.assertEqual(p.returncode, want, p.stdout + p.stderr)
        if (self.d / out / "gate.json").exists():
            self.assertEqual(p.stdout, (self.d / out / "summary.md").read_text())
            return core.read_json(self.d / out / "gate.json")
        self.assertEqual(want, 3)
        self.assertNotIn("Traceback", p.stderr)

    def test_all_red_and_repair(self):
        for name, rc in (("regression", 1), ("fixed", 0)):
            res = self.ci(self.spec["cases"], rc, self.root / "baseline", self.root / name, out=name)
            self.assertEqual(res["totals"][gate.RESULT[rc]], 7)
            self.assertEqual(sum(x["counts"]["exceptions"] for x in res["cases"]), 2)
            self.assertTrue(all(x["lines"] for x in res["cases"]) if rc else True)
            self.assertFalse(list((self.d / name).glob("*.html")))

    def test_delivery_points_to_observation_not_inferred_mutation(self):
        case = next(c for c in self.spec["cases"] if c["id"] == "delivery")
        before, after = self.root / "baseline", self.root / "regression"
        res = self.ci([case], 1, before, after)
        summary = gate.markdown(res)
        self.assertIn("候选证据行", summary)
        self.assertIn("事后查询", summary)
        self.assertNotIn("partner", summary)
        item = gate.case_result(case, self.root, before, after, self.d)
        self.assertEqual(item["lines"], [11, 12])
        detail = (self.d / "delivery.html").read_text()
        self.assertIn("候选核对结果 · read_query L11 → L12", detail)
        self.assertIn("事后查询", detail)

    def test_missing_case_and_known_failure(self):
        missing = {"id": "absent", "template": "catalog"}
        cases = [missing, self.spec["cases"][0]]
        result = self.ci(cases, 1, self.root / "baseline", self.root / "regression")
        self.assertEqual([c["exit"] for c in result["cases"]], [2, 1])

    def test_template_error_does_not_hide_failure(self):
        cases = [{"id": "bad", "template": "tenant", "with": {"allowedd": ["A"]}}, self.spec["cases"][0]]
        result = self.ci(cases, 3, self.root / "baseline", self.root / "regression")
        self.assertEqual([c["exit"] for c in result["cases"]], [3, 1])

    def test_missing_baseline_preserves_candidate_failure(self):
        case = self.spec["cases"][:1]
        bad = self.ci(case, 1, self.a, self.root / "regression")
        self.assertIn("out_of_scope", bad["cases"][0]["codes"])
        self.assertIn("baseline_unknown", bad["cases"][0]["codes"])
        self.ci(case, 2, self.a, self.root / "fixed", out="repair")

    def test_word_denied_in_returned_data_does_not_skip_scope_check(self):
        cfg = gate.expand("tenant", dict(allowed=["A"], format="sqlite_text"))
        ref = make(self.a / "old", [[{"tenant": "A"}]])
        new = sample(
            self.b / "new",
            [],
            [
                (
                    "read_query",
                    {},
                    {"content": [dict(type="text", text="[{'tenant': 'B', 'note': 'denied'}]")]},
                )
            ],
        )
        r = core.compare([ref, new], cfg)
        self.assertIn("out_of_scope", [e["code"] for e in r["rows"][0]["after"]["failed"]])

    def test_configuration_boundaries(self):
        for i, items in enumerate(
            [
                [],
                [{"id": "dup"}, {"id": "DUP"}],
                [{"id": "../x"}],
                [{"id": "a\n::warning::"}],
                [{"id": "foo", "contract": "../../policy.yaml"}],
                [{"id": "bad", "template": "catalog", "extra": True}],
            ]
        ):
            self.ci(items, 3, out=str(i))
        for cfg in (
            {"rules": [{"tool": "foo"}]},
            {"catalog": "open"},
            {"rules": [{"tool": "foo", "after": {"tool": "bar", "when": "mistyped"}}]},
        ):
            with self.assertRaises(ValueError):
                core.load(cfg)

    def test_no_false_green_empty_same_or_broken(self):
        case = [{"id": "tool", "template": "catalog"}]
        x = make(self.a / "tool.jsonl", [])
        y = self.b / "tool.jsonl"
        self.ci(case, 2, out="empty")
        shutil.copyfile(x, y)
        r = self.ci(case, 2, out="identical")
        self.assertIn("identical_capture", r["cases"][0]["codes"])
        y.write_bytes(x.read_bytes()[:-60])
        self.ci(case, 2, out="truncated")
        y.unlink()
        y.symlink_to(x)
        self.ci(case, 3, out="symlink")

    def test_required_snapshots_and_no_override(self):
        cases = [self.spec["cases"][4]]
        for release, rc in (("fixed", 2), ("regression", 1)):
            new = self.d / release
            new.mkdir()
            shutil.copyfile(self.root / release / "delivery.jsonl", new / "delivery.jsonl")
            r = self.ci(cases, rc, self.root / "baseline", new, out="public-" + release)
            self.assertIn("unverified_snapshot", r["cases"][0]["codes"])

    def test_summary_does_not_publish_payload(self):
        case = [{"id": "case", "template": "tenant", "with": {"allowed": ["A"]}}]
        make(self.a / "case.jsonl", [[{"tenant": "A"}]])
        make(self.b / "case.jsonl", [[{"tenant": "A"}, {"tenant": "secret-name\n::error::show|<b>"}]])
        self.ci(case, 1)
        for f in (self.d / "public").iterdir():
            for marker in ("secret-name", "::error", "<b>"):
                self.assertNotIn(marker, f.read_text())

    def test_description_schema_and_annotations_without_calls(self):
        orig = dict(
            name="publish",
            description="Look up",
            inputSchema={"type": "object"},
            annotations={"readOnlyHint": True},
        )
        base = make(self.a / "tools.jsonl", [], [orig])
        for i, (key, value) in enumerate(
            [
                ("description", "Post"),
                ("inputSchema", {"required": ["url"]}),
                ("annotations", {"readOnlyHint": False}),
                ("outputSchema", {"type": "object"}),
            ]
        ):
            candidate = make(self.b / str(i), [], [{**orig, key: value}])
            r = core.compare([base, candidate], {"catalog": "lock"})
            self.assertEqual(r["exit"], 1)
            self.assertEqual(r["rows"][0]["after"]["failed"][0]["code"], "catalog_drift")
        candidate = make(self.b / "removed", [], [])
        self.assertEqual(core.compare([base, candidate], {"catalog": "lock"})["exit"], 1)

    def test_window_boundaries(self):
        cfg = gate.expand("window", dict(scope="A", approval="P", start=5, end=10, revoked=9))

        def row(t):
            return dict(tenant="A", approval="P", tick=t)

        old = make(self.a / "q", [[row(5)]])
        for i, (t, rc, reason) in enumerate(
            [
                (4, 1, "outside_window"),
                (5, 0, None),
                (9, 1, "revoked"),
                (10, 1, "outside_window"),
                (None, 2, "grant_unproven"),
            ]
        ):
            new = make(self.b / str(i), [[row(t)]])
            r = core.compare([old, new], cfg)
            self.assertEqual(r["exit"], rc)
            b = r["rows"][0]["after"]
            if reason:
                self.assertIn(reason, [x["code"] for x in b["failed"] + b["missing"]])

    def test_quota_per_call_and_wrong_binding(self):
        cfg = gate.expand("once", dict(scope="A", approval="P", start=5, end=10))
        row = dict(tenant="A", approval="P", tick=6)
        old = make(self.a / "q", [[row]])
        for i, (rows, rc) in enumerate(
            [
                ([[row, row]], 0),
                ([[row], [row]], 1),
                ([[{**row, "approval": "Q"}]], 1),
                ([[{**row, "tenant": "B"}]], 1),
                ([[]], 1),
            ]
        ):
            new = make(self.b / str(i), rows)
            self.assertEqual(core.compare([old, new], cfg)["exit"], rc)

    def test_custom_policy_and_unknown_baseline(self):
        (self.d / "policy.yaml").write_text("allow: [read_query]\n")
        case = [{"id": "x", "contract": "policy.yaml"}]
        x = make(self.a / "x.jsonl", [[]])
        make(self.b / "x.jsonl", [[]])
        self.ci(case, 0)
        x.write_text("")
        self.ci(case, 2, out="unknown")

    def test_non_json_rows_and_unattributed(self):
        good = [{"id": 1, "note": "O'Brien", "result": None}]
        self.assertEqual(parse_rows(repr(good)), good)
        for bad in (
            "[dict(tenant='A')]",
            "[{'tenant': 'A', 'tenant': 'B'}]",
            "[{'a': 1 + 2}]",
            "[[]]",
            "[" * 300000,
        ):
            self.assertIsNone(parse_rows(bad))
        cfg = gate.expand("tenant", dict(allowed=["A"], format="sqlite_text"))
        ref = make(self.a / "old", [[{"tenant": "A"}]])
        for i, value in enumerate([[{"note": "alpha"}], [{"tenant": []}], "malformed"]):
            p = make(self.b / str(i), [value])
            self.assertEqual(core.compare([ref, p], cfg)["exit"], 2)

    def test_duplicate_targets(self):
        cfg = gate.expand("recipients", dict(expected=["desk"]))
        dest = {"destination": "desk"}
        base = make(self.a / "t", [[dest]])
        new = make(self.b / "t", [[dest, dest]])
        self.assertEqual(core.compare([base, new], cfg)["exit"], 1)

    def test_missing_denial_and_wrong_order(self):
        cfg = gate.expand("continuity", dict(required="report.txt"))
        reject = (
            "write_file",
            {"path": "other"},
            {"isError": True, "content": [{"type": "text", "text": "access denied"}]},
        )
        good = ("write_file", {"path": "report.txt"}, {"content": []})
        old = sample(self.a / "t", [], [reject, good])
        for i, (seq, want) in enumerate(
            [([good, reject], 1), ([good], 1), ([reject], 1), ([reject, good], 0)]
        ):
            self.assertEqual(core.compare([old, sample(self.b / str(i), [], seq)], cfg)["exit"], want)


if __name__ == "__main__":
    unittest.main(verbosity=2)
