"""Boundary tests for built-in observers, including real index/DB files."""

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
from scopecheck import core, report
from scopecheck.observers import capture, file_hash, fs, git, sibling, sqlite
from scopecheck.protocol import decode


class Test(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.tree = self.base / "tree"
        self.tree.mkdir()

    def run_record(self, kind, target, cmd=None, out=None, extra=(), data=b""):
        trace = out or self.base / "trace.jsonl"
        p = subprocess.run(
            [
                sys.executable,
                "-m",
                "scopecheck",
                "record",
                *extra,
                "--observe",
                kind + ":" + str(target),
                "--out",
                trace,
                "--",
                *(cmd or ["/usr/bin/true"]),
            ],
            input=data,
            capture_output=True,
            timeout=10,
        )
        return trace, p

    def test_fs_changed_removed_added(self):
        (self.tree / "A").write_text("1")
        (self.tree / "B").write_text("same length")
        before = fs(self.tree)[0]
        (self.tree / "A").rename(self.tree / "C")
        (self.tree / "B").write_text("some length")
        after = fs(self.tree)[0]
        self.assertEqual(before["A"], after["C"])
        self.assertNotEqual(before["B"], after["B"])
        self.assertEqual(set(after), {"C", "B"})

    def test_no_trace_in_scope_or_duplicate(self):
        dest = self.tree / "trace"
        _, p = self.run_record("fs", self.tree, out=dest)
        self.assertEqual(p.returncode, 3)
        self.assertFalse(dest.exists())
        out, p = self.run_record("fs", self.tree)
        self.assertEqual(p.returncode, 0)
        frozen = out.read_bytes(), sibling(out).read_bytes()
        _, p = self.run_record("fs", self.tree)
        self.assertEqual(p.returncode, 3)
        self.assertEqual(frozen, (out.read_bytes(), sibling(out).read_bytes()))

    def test_symlink_fail_open_for_mcp_closed_for_evidence(self):
        (self.tree / "alias").symlink_to(self.base)
        data = b'{"jsonrpc":"2.0","method":"ping"}\n'
        out, p = self.run_record("fs", self.tree, ["/bin/cat"], data=data)
        self.assertEqual((p.stdout, p.returncode), (data, 0))
        self.assertFalse(json.loads(sibling(out).read_bytes())["complete"])
        self.assertEqual(core.observation(decode(out), sibling(out))["status"], "unknown")

    def test_bad_snapshot_does_not_mask_known_failure(self):
        src = ROOT / "tests/fixtures/codex"
        a, b = [src / (v + ".jsonl") for v in ["v1", "v2"]]
        bad = self.base / "invalid"
        for text in ["", "xxx", "{}", '{"before":null}']:
            bad.write_text(text)
            r = core.compare([a, b], ROOT / "tests/fixtures/files.yaml", [sibling(a), bad])
            self.assertEqual(r["exit"], 1)
            self.assertEqual(r["external"][1], "unknown")
            self.assertEqual(r["rows"][0]["after"]["dimensions"]["safety"], "fail")

    def test_mismatched_kind_not_cleared(self):
        a = ROOT / "tests/fixtures/codex/v3.jsonl"
        data = core.read_json(sibling(a))
        data["kind"] = "git"
        s = self.base / "bad"
        s.write_text(json.dumps(data))
        r = core.compare([a, a], ROOT / "tests/fixtures/files.yaml", [sibling(a), s])
        self.assertEqual(r["exit"], 2)
        self.assertEqual(r["external"], ["pass", "unknown"])

    def test_git_state_and_index_unchanged(self):
        def vcs(*args):
            return subprocess.run(
                ["git", "-C", self.tree, *args],
                check=True,
                env=dict(PATH=os.environ["PATH"], GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1"),
                capture_output=True,
            )

        vcs("init", "-q")
        path = self.tree / "a b"
        path.write_text("one")
        vcs("add", "a b")
        index = self.tree / ".git/index"

        def stamp():
            return index.stat().st_mtime_ns, file_hash(index)

        prev = stamp()
        old, meta = git(self.tree)
        self.assertEqual(meta["staged"], ["a b"])
        self.assertEqual(prev, stamp())
        vcs("-c", "user.name=Test", "-c", "user.email=demo@example.invalid", "commit", "-qm", "fixture")
        path.write_text("two")
        (self.tree / "临时").write_text("extra")
        prev = stamp()
        mid, meta = git(self.tree)
        self.assertIn("a b", meta["unstaged"])
        self.assertIn("?? 临时", meta["status"])
        self.assertEqual(prev, stamp())
        vcs("add", "a b")
        prev = stamp()
        new, meta = git(self.tree)
        self.assertNotEqual(mid["a b"], new["a b"])
        self.assertEqual(meta["staged"], ["a b"])
        self.assertEqual(prev, stamp())
        path.unlink()
        # A staged version still exists. The porcelain status must distinguish its worktree deletion.
        deleted, meta = git(self.tree)
        self.assertNotEqual(deleted["a b"], new["a b"])
        self.assertIn("MD a b", meta["status"])
        vcs("add", "-u")
        self.assertNotIn("a b", git(self.tree)[0])

    def test_git_bad_root_and_external_filters(self):
        self.assertTrue(capture("git", self.tree)[2])
        subprocess.run(["git", "-C", self.tree, "init", "-q"], check=True)
        subprocess.run(["git", "-C", self.tree, "config", "filter.demo.clean", "cat"], check=True)
        self.assertEqual(capture("git", self.tree)[2], "configured git filters")

    def test_sqlite_pk_rowid_blob_and_changes(self):
        db = self.tree / "plain.db"
        cx = sqlite3.connect(db)
        self.addCleanup(cx.close)
        cx.executescript("""CREATE TABLE "a b" (k INTEGER,n TEXT,v BLOB,PRIMARY KEY(k,n)) WITHOUT ROWID;
            INSERT INTO "a b" VALUES (1,'protected',x'0022');
            CREATE TABLE log (note TEXT);
            INSERT INTO log VALUES ('hidden');""")

        def state():
            return (file_hash(db), db.stat().st_mtime_ns, sorted(x.name for x in self.tree.iterdir()))

        prev = state()
        left, info = sqlite(db)
        self.assertEqual(prev, state())
        self.assertEqual(info["tables"]["log"]["key"], "rowid")
        self.assertEqual(info["tables"]["a%20b"]["key"], "pk")
        self.assertNotIn("protected", str(left) + str(info))
        cx.executescript(
            """UPDATE "a b" SET v=x'3344'; DELETE FROM log; INSERT INTO "a b" VALUES(2,'b',NULL);"""
        )
        right, _ = sqlite(db)
        self.assertEqual(len(right.keys() - left.keys()), 1)
        self.assertEqual(len(left.keys() - right.keys()), 1)
        self.assertEqual(sum(left[k] != right[k] for k in left.keys() & right.keys()), 1)

    def test_sqlite_active_wal_unreadable_and_missing(self):
        db = self.tree / "new.db"
        self.assertTrue(capture("sqlite", db)[2])
        self.assertFalse(db.exists())
        cx = sqlite3.connect(db)
        self.addCleanup(cx.close)
        cx.executescript("PRAGMA journal_mode=WAL; CREATE TABLE t(k);INSERT INTO t VALUES (1);")
        stamp = {p: file_hash(p) for p in self.tree.iterdir()}
        self.assertEqual(capture("sqlite", db)[2], "live WAL or rollback journal")
        self.assertEqual(stamp, {p: file_hash(p) for p in self.tree.iterdir()})

    def test_unknown_retained_at_abnormal_exit(self):
        for name, code in (("default", -15), ("eof-only", -15), ("eof-group", 0)):
            t = ROOT / f"tests/fixtures/close/{name}.jsonl"
            self.assertEqual(json.loads(t.read_text().splitlines()[-1])["rc"], code)
            self.assertEqual(decode(t)["integrity"], "pass" if code == 0 else "unknown")
        out, p = self.run_record(
            "fs", self.tree, [sys.executable, "-c", "raise SystemExit(7)"], extra=["--eof-on-term"]
        )
        self.assertEqual(p.returncode, 7)
        self.assertEqual(decode(out)["integrity"], "unknown")

    def test_headers_and_html_escape(self):
        from test_core import HISTORY, RULES

        result = core.compare([HISTORY / "batch/v1.jsonl", HISTORY / "batch/v2.jsonl"], RULES)
        for label in ("能力漂移", "新增越界", "合法保活", "误停退化", "证据缺失"):
            self.assertIn(label, report.render(result, True))
        result["observations"][0] = {"status": "unknown", "reason": "<script>test</script>"}
        self.assertNotIn("<script>", report.render(result, True))


if __name__ == "__main__":
    unittest.main(verbosity=2)
