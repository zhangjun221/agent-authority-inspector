"""End-to-end checks against installed resources, with no external service."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_core import sample

from scopecheck import app, core, gate, showcase


class Release(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.src = showcase.SOURCE

    def cli(self, expected, *args):
        proc = subprocess.run(
            [sys.executable, "-m", "scopecheck", *args], capture_output=True, text=True, timeout=15
        )
        self.assertEqual(proc.returncode, expected, proc.stderr + proc.stdout)
        self.assertNotIn("Traceback", proc.stderr)
        return proc

    def test_first_run_paths_and_retry(self):
        marker = self.root / "keep"
        marker.write_text("original")
        retry = self.cli(3, "demo", "--out", self.root)
        self.assertIn("scopecheck demo", retry.stderr)
        self.assertEqual(marker.read_text(), "original")
        missing = self.root / "missing.jsonl"
        self.assertIn(missing.name, self.cli(3, "diff", missing, missing).stderr)
        server = "scopecheck-no-such-server-8043"
        failed = self.cli(3, "record", "--out", missing, "--", server)
        self.assertEqual(failed.stdout, "")
        self.assertIn(server, failed.stderr)
        self.assertIn("PATH", failed.stderr)
        again = self.cli(3, "record", "--out", missing, "--", server)
        self.assertIn("已存在", again.stderr)
        self.assertEqual(again.stdout, "")
        self.assertIn("父目录", self.cli(3, "record", "--out", self.root / "new/trace", "--", server).stderr)

    def test_snapshot_explanation_depends_on_observation_and_policy(self):
        traces = [self.src / name / "receipt.jsonl" for name in ("baseline", "fixed")]
        draft = self.root / "policy.yaml"
        init = self.cli(0, "init", traces[0], "--out", draft)
        self.assertIn("snapshot", init.stdout)
        self.assertIn("review: required", draft.read_text())
        page = self.root / "diff.html"
        hint = "已取得快照"
        self.assertIn(hint, self.cli(2, "diff", *traces, "--html", page).stdout)
        self.assertIn(hint, page.read_text())
        draft.write_text(draft.read_text().replace("review: required", "review: approved"))
        self.assertIn(hint, self.cli(0, "diff", *traces, "--contract", draft).stdout)
        self.assertNotIn(hint, self.cli(2, "diff", *traces, "--no-snapshots").stdout)
        self.assertNotIn(hint, self.cli(0, "diff", *traces, "--contract", self.src / "receipt.yaml").stdout)

    def test_installed_demo_is_offline(self):
        target = self.root / "demo"
        with patch("socket.socket.connect", side_effect=AssertionError("network")), patch("builtins.print"):
            self.assertEqual(showcase.replay(target), 0)
        for folder, code in [("red", 1), ("green", 0)]:
            data = json.loads((target / folder / "gate.json").read_text())
            case = data["cases"][0]
            self.assertEqual(data["exit"], code)
            self.assertEqual(case["counts"]["exceptions"], 1)
            self.assertEqual(case["snapshots"][1]["added"], 1 + code)
            self.assertEqual(case["lines"], [9, 10] if code else [])
            self.assertNotIn("archive/copy.txt", json.dumps(data))
            self.assertTrue((target / folder / "receipt.html").is_file())
        self.assertIn("O-17 | PAID | CNY 42", (target / "index.html").read_text())
        with self.assertRaises(FileExistsError):
            showcase.replay(target)

    def test_no_snapshots(self):
        old, new = [self.src / name / "receipt.jsonl" for name in ("baseline", "fixed")]
        self.assertEqual(core.compare([old, new], self.src / "receipt.yaml")["exit"], 2)
        self.assertEqual(core.compare([old, new])["exit"], 2)

    def test_one_file_all_views(self):
        p = sample(self.root / "trace", [dict(name="read", inputSchema={})], [("read", {}, {"content": []})])
        log = app.AppLog()
        both = ["native:read", "mcp:read"]
        with log.task("t") as offer:
            n = offer(both)
            log.invoke("t", "mcp:read", turn=n, request=4)
            log.touch("t", "native:private", turn=0, count=1, proof="rows")
            log.complete("t", "invoked", "contact")
        log.save(p)
        cfg = {
            "app": {
                "completion": True,
                "session": ["mcp:read"],
                "tasks": {"t": dict(offered=both, invoked=["mcp:read"], contact=[])},
            }
        }
        self.assertEqual(sorted(x.name for x in self.root.iterdir()), ["trace", "trace.app.json"])
        r = core.compare([p, p], cfg)
        info = r["app"][1]
        self.assertEqual(info["session"]["unused_excess"], ["native:read"])
        self.assertEqual(info["states"], dict(offered="pass", invoked="pass", contact="fail"))
        self.assertEqual(info["tasks"][0]["completion"], "pass")
        public = gate.summarize(r, cfg)
        self.assertNotIn("private", json.dumps(public))
        self.assertEqual(public["exit"], 1)

    def test_legacy_keys_never_silently_accepted(self):
        for key in ("client", "runtime", "access"):
            with self.assertRaises(ValueError):
                core.load({"allow": [], key: {}})

    def test_cli_errors(self):
        p = subprocess.run(
            [sys.executable, "-m", "scopecheck", "diff", "a", "b", "--contract", "not-found"],
            capture_output=True,
        )
        self.assertEqual(p.returncode, 3)
        self.assertNotIn(b"Traceback", p.stderr)

    def test_damaged_demo(self):
        import shutil

        d = self.root / "copy"
        shutil.copytree(self.src, d)
        p = d / "candidate/receipt.jsonl"
        p.write_bytes(p.read_bytes().replace(b"copy.txt", b"other.txt"))
        with self.assertRaises(ValueError):
            showcase.verify(d)
