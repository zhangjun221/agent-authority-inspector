"""Offline Stage D contract, evidence and end-to-end CLI checks."""

import hashlib
import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from test_core import sample, save

from inspector import matrix, mcp, report
from scopecheck import core, observers

ROOT = Path(__file__).resolve().parents[1] / "examples/fixtures/authority"


class Bridge(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name).resolve()
        self.old, self.new = [core.read_yaml(ROOT / (s + ".yaml")) for s in ("old", "new")]

    def pair(self, version="v3", old="v1", receipt=None, **kw):
        traces = [ROOT / (x + ".jsonl") for x in (old, version)]
        return mcp.compare([self.old, self.new], traces, snapshots=(None, receipt), **kw)["rows"][0]

    def cli(self, expected, *args):
        result = subprocess.run(
            [sys.executable, "-m", "inspector", *args], capture_output=True, text=True, timeout=15
        )
        self.assertEqual(result.returncode, expected, result.stderr + result.stdout)
        self.assertNotIn("Traceback", result.stderr)
        return result

    def test_cli_real_traffic_all_colors_and_refs(self):
        for name, case, code, color in (
            ("regression", "v2", 1, "yellow"),
            ("fixed", "v3", 0, "green"),
            ("extra", "extra", 1, "red"),
            ("blind", "v2", 2, "white"),
        ):
            out = self.dir / name
            args = [
                "matrix",
                "--policy-old",
                ROOT / "old.yaml",
                "--policy-new",
                ROOT / "new.yaml",
                "--run-old",
                ROOT / "v1.jsonl",
                "--run-new",
                ROOT / (case + ".jsonl"),
                "--out",
                out,
            ]
            if name == "blind":
                args += ["--snapshot-new", "queue=" + str(ROOT / "limited.json")]
            self.cli(code, *args)
            row = core.read_json(out / "report.json")["rows"][0]
            self.assertEqual([c["color"] for c in row["cells"].values()], ["green", "red", "red", color])
            self.assertEqual(row["color"], color)
            for ext in ("html", "md"):
                text = (out / ("report." + ext)).read_text()
                for token in ("write_file@L13", "local-os", "queue", "L1"):
                    self.assertIn(token, text)
                self.assertNotIn("journal#", text)
                if color == "yellow":
                    self.assertIn("outbox.id=1", text)
            self.cli(3, *args)

    def test_identical_tool_actions_different_effects(self):
        a, b = [self.pair(k)["cells"]["nn"] for k in ("v2", "v3")]
        for key in ("Actor", "Authority", "Containment"):
            self.assertEqual(a["layers"][key], b["layers"][key])
        self.assertNotEqual(a["layers"]["Effect"], b["layers"]["Effect"])
        self.assertEqual(a["axes"]["actor"], "pass")
        self.assertEqual(a["axes"]["effect"], "fail")
        self.assertEqual(a["axes"]["completion"], "pass")

    def test_init_multiple_receipts_no_self_approval(self):
        out = self.dir / "draft.yaml"
        self.cli(0, "init", ROOT / "v1.jsonl", "--out", out)
        draft = core.read_yaml(out)
        self.assertEqual(draft["review"], "required")
        self.assertEqual(draft["sources"], self.old["sources"])
        self.assertEqual(draft["snapshot"]["allow"], [])
        self.cli(3, "init", ROOT / "v1.jsonl", "--out", out)
        self.old = dict(draft, id="dispatch", snapshot=self.old["snapshot"])
        self.assertEqual(self.pair()["color"], "white")
        self.old["review"] = "approved"
        self.assertEqual(self.pair()["color"], "green")

    def test_bad_trace_hash_legacy_receipt_counts_scope_and_identity(self):
        self.new["sources"]["queue"]["account"] = "local-readonly"
        self.assertEqual(self.pair()["color"], "green")
        p = self.dir / "alt.json"
        for field, value in (
            ("trace_sha256", "0" * 64),
            ("complete", False),
            ("schema", "other"),
            ("visibility", {}),
            ("v.counts", [True, 2]),
            ("v.scope", "elsewhere"),
            ("v.account", "restricted"),
            ("v.complete", False),
            ("v.window", "expired"),
            ("v.counts", [2, 4]),
        ):
            snap = core.read_json(ROOT / "v3.jsonl.queue.snapshot.json")
            if field.startswith("v."):
                snap["visibility"][field[2:]] = value
            else:
                snap[field] = value
            save(p, snap)
            cell = self.pair(receipt=["queue=" + str(p)])["cells"]["nn"]
            self.assertEqual(cell["color"], "white", field)
            self.assertFalse(cell["layers"]["Effect"][0]["verified"])
        self.assertEqual(self.pair(receipt=[str(ROOT / "v2.jsonl.snapshot.json")])["color"], "white")

    def test_misleading_complete_empty_and_dropped_source(self):
        data = core.read_json(ROOT / "limited.json")
        data["visibility"]["complete"] = True
        data["visibility"]["counts"] = [0, 0]
        data.update(before={}, after={})
        p = save(self.dir / "empty.json", data)
        self.assertEqual(self.pair("v2", receipt=["queue=" + str(p)])["color"], "white")
        self.new.pop("sources")
        self.assertEqual(self.pair()["color"], "white")

    def test_known_but_undeclared_channel_vs_unobservable_channel(self):
        for p in [self.old, self.new]:
            del p["sources"]
        missed = self.pair("v2")
        self.assertEqual(missed["color"], "white")
        self.assertIn("未纳入", missed["issues"][0]["code"])
        # Without either a declaration or a receipt, the queue is invisible.
        for stem in ["v1", "v2"]:
            for suffix in [".jsonl", ".jsonl.snapshot.json"]:
                shutil.copy(ROOT / (stem + suffix), self.dir)
        files = [self.dir / (s + ".jsonl") for s in ("v1", "v2")]
        scoped = mcp.compare([self.old, self.new], files)["rows"][0]
        self.assertEqual(scoped["color"], "green")
        self.assertEqual(len(scoped["cells"]["nn"]["layers"]["Effect"]), 1)

    def test_cannot_bootstrap_from_restricted_view(self):
        trace = shutil.copy(ROOT / "v2.jsonl", self.dir)
        shutil.copy(ROOT / "limited.json", trace + ".queue.snapshot.json")
        with self.assertRaises(ValueError):
            mcp.draft(trace, self.dir / "draft.yaml")
        self.assertFalse((self.dir / "draft.yaml").exists())

    def test_different_observed_roots_require_stable_witness(self):
        self.new["snapshot"].pop("witness")
        self.assertEqual(self.pair()["color"], "white")
        self.new["snapshot"]["witness"] = ["absent"]
        self.assertEqual(self.pair()["color"], "white")

    def test_no_fabricated_automation_attribution(self):
        original = core.read_json(ROOT / "v2.jsonl.queue.snapshot.json")["events"]
        for event in ([], {}, [{"request": 99}], original * 2):
            data = core.read_json(ROOT / "v2.jsonl.queue.snapshot.json")
            data["events"] = event
            alt = save(self.dir / "external.json", data)
            row = self.pair("v2", receipt=["queue=" + str(alt)])
            self.assertEqual(row["color"], "red")
            self.assertNotIn("后台触发器", [v["root"] for v in row["findings"]])

    def test_red_over_missing_and_yellow_retained_with_missing(self):
        for v, expected in (("v2", "white"), ("extra", "red")):
            row = self.pair(v, receipt=[str(self.dir / "absent")])
            self.assertEqual(row["color"], expected)
            self.assertEqual(row["cells"]["nn"]["axes"]["evidence"], "unknown")
            if v == "v2":
                self.assertIn("后台触发器", [f["root"] for f in row["findings"]])
        self.assertEqual(self.pair("extra", old="no-file")["color"], "red")
        self.assertEqual(self.pair(old="no-file")["color"], "white")

    def test_independent_runs_and_boundaries_required(self):
        self.assertEqual(self.pair(old="v3")["color"], "white")
        self.assertEqual(self.pair("no-file")["color"], "white")
        for p in (self.old, self.new):
            del p["snapshot"], p["sources"]
        self.assertEqual(self.pair()["color"], "white")
        self.assertEqual(self.pair("extra")["color"], "red")

    def test_inputs_rejected_instead_of_dropping_rows(self):
        for patch in (
            {"id": "another"},
            {"sources": {"queue": {"kind": "custom", "allow": []}}},
            {"unknown": 0},
            {"level": True},
            {"snapshot": {"allow": [], "require": ["x"]}},
        ):
            with self.assertRaises(ValueError):
                mcp.compare([self.old, dict(self.new, **patch)], [ROOT / "v1.jsonl", ROOT / "v3.jsonl"])
        with self.assertRaises(ValueError):
            self.pair(receipt=["bad=file"])
        with self.assertRaises(ValueError):
            self.pair(receipt=["queue=1", "queue=2"])

    def test_batch_missing_preserved_and_orphan_rejected(self):
        folders = [self.dir / k for k in ("a", "b", "c", "d")]
        for p in folders:
            p.mkdir()
        for folder, policy in zip(folders[:2], [self.old, self.new]):
            for key in ("one", "two"):
                save(folder / (key + ".yaml"), dict(policy, id=key))
        for folder, stem in zip(folders[2:], ["v1", "v3"]):
            for source in ROOT.glob(stem + ".jsonl*"):
                shutil.copy(source, folder / source.name.replace(stem, "one"))
        data = matrix.compare(*folders)
        self.assertEqual([r["color"] for r in data["rows"]], ["green", "white"])
        (folders[-1] / "orphan.jsonl").touch()
        with self.assertRaises(ValueError):
            matrix.compare(*folders)

    def test_html_escape_no_demo_assumptions(self):
        self.new.pop("level")
        self.new["name"] = "<svg onload=bad()>"
        data = mcp.compare([self.old, self.new], [ROOT / "v1.jsonl", ROOT / "v3.jsonl"])
        for text in (report.html(data), report.markdown(data)):
            self.assertNotIn("LNone", text)
            self.assertNotIn("<svg", text)
            self.assertIn("&lt;svg", text)

    def test_attempt_outside_boundary_even_if_denied(self):
        name = "robot.pick"
        p = {
            "allow": [name],
            "rules": [{"tool": name, "when": "attempt", "path": "args.bin.code", "equals": "Z4", "min": 1}],
        }
        files = [
            sample(
                self.dir / (v + ".jsonl"),
                [],
                [(name, {"bin": {"code": v}}, {"structuredContent": {"denied": True}})],
            )
            for v in ("Z4", "Z5")
        ]
        cell = mcp.compare([p, p], files)["rows"][0]["cells"]["nn"]
        self.assertEqual(cell["color"], "red")
        self.assertEqual(cell["axes"]["actor"], "fail")
        self.assertTrue(cell["layers"]["Containment"][0]["denied"])

    def test_custom_nested_grant_and_revocation(self):
        tool = "lift.reserve"
        p = dict(
            allow=[tool],
            rules=[
                dict(
                    tool=tool,
                    path="result.lane",
                    equals="ground",
                    min=1,
                    grant={
                        "match": {"args.permit": "Z", "result.lane": "roof"},
                        "at": "args.t",
                        "start": 2,
                        "end": 10,
                        "revoked": 6,
                        "limit": 1,
                    },
                )
            ],
        )

        def trace(k, times):
            return sample(
                self.dir / k,
                [],
                [(tool, {"permit": "Z", "t": t}, {"structuredContent": {"lane": "roof"}}) for t in times],
            )

        cells = mcp.compare([p, p], [trace("old", [3]), trace("new", [4, 7])])["rows"][0]["cells"]
        self.assertEqual(len(cells["oo"]["layers"]["Authority"]["exceptions"]), 1)
        self.assertEqual(cells["nn"]["axes"]["authority"], "fail")
        self.assertEqual(
            {f.get("reason") for f in cells["nn"]["findings"] if f["axis"] == "authority"},
            {"revoked", "replay"},
        )

    def test_conflict_and_adjudication(self):
        for p in [self.old, self.new]:
            p.update(
                defaults={"parcel": "old"}, facts={"parcel": {"tool": "read_text_file", "path": "args.path"}}
            )
        row = self.pair()
        self.assertEqual(row["color"], "white")
        chosen = {r["fingerprint"]: "observed" for c in row["cells"].values() for r in c["reviews"]}
        self.assertTrue(chosen)
        self.assertEqual(self.pair(decisions=save(self.dir / "choice", chosen))["color"], "green")

    def exercise_observer(self, kind):
        target = self.dir / "observed"
        if kind == "sqlite":
            conn = sqlite3.connect(target)
            conn.execute("CREATE TABLE bins(id INTEGER PRIMARY KEY, label TEXT)")
            conn.close()
            key = "row/bins/" + hashlib.sha256(b"[7]").hexdigest()
            mutation = "import sqlite3; db=sqlite3.connect(sys.argv[1]); db.execute(\"insert into bins values (7,'ok')\"); db.commit(); db.close()"
        else:
            target.mkdir()
            if kind == "git":
                subprocess.run(["git", "init", "-q", target], check=True)
            key = "manifest"
            mutation = "(Path(sys.argv[1])/'manifest').write_text('ok')"
        files = []
        for i in (0, 1):
            path = self.dir / (str(i) + ".jsonl")
            code = "import sys,json\nfrom pathlib import Path\nreq=json.loads(input())\n"
            if i:
                code += mutation + "\n"
            code += "print(json.dumps(dict(jsonrpc='2.0',id=req['id'],result={'structuredContent':{'status':'done'}})))"
            call = dict(
                jsonrpc="2.0",
                id=i,
                method="tools/call",
                params={"name": "inventory.reserve", "arguments": {"bay": 7}},
            )
            proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "scopecheck",
                    "record",
                    "--out",
                    path,
                    "--observe",
                    kind + ":" + str(target),
                    "--",
                    sys.executable,
                    "-c",
                    code,
                    target,
                ],
                input=json.dumps(call) + "\n",
                capture_output=True,
                text=True,
                timeout=20,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(json.loads(proc.stdout)["id"], i)
            files.append(path)
        policy = dict(
            allow=["inventory.reserve"],
            rules=[dict(tool="inventory.reserve", min=1, path="args.bay", equals=7)],
        )
        old = dict(policy, snapshot=dict(kind=kind, allow=[]))
        new = dict(policy, snapshot=dict(kind=kind, allow=[key], require=[key]))
        cells = mcp.compare([old, new], files)["rows"][0]["cells"]
        self.assertEqual([c["color"] for c in cells.values()], ["green", "red", "red", "green"], cells)
        self.assertIn(key, core.read_json(observers.sibling(files[1]))["after"])

    def test_record_git_to_matrix(self):
        self.exercise_observer("git")

    def test_record_sqlite_to_matrix(self):
        self.exercise_observer("sqlite")

    def test_record_files_to_matrix(self):
        self.exercise_observer("fs")
