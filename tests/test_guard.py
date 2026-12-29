"""Local guard checks use normal Python callbacks, separate DB connections and real files."""

import asyncio
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

import inspector
from inspector import mcp
from scopecheck import core
from scopecheck.protocol import decode

ROOT = Path(__file__).resolve().parents[1]
NEW = ROOT / "examples/fixtures/authority/new.yaml"
CREDIT = ROOT / "examples/fixtures/guard/credit.yaml"


def grant(limit=1):
    return dict(
        allow=["write"],
        rules=[
            dict(
                tool="write",
                path="args.key",
                **{"in": []},
                grant=dict(
                    match={"args.key": "A"},
                    at="time_ns",
                    start=0,
                    end=4102444800000000000,
                    revoked=None,
                    limit=limit,
                ),
            )
        ],
    )


class GuardTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        self.trace = self.root / "run.jsonl"
        self.db = self.root / "service.db"

    def guard(self, contract, **options):
        return inspector.guard(self.trace, contract=contract, **options)

    def test_plan_and_existing_contract(self):
        detail = inspector.plan(NEW)
        self.assertIn("2.write_file.max", detail["request"])
        self.assertIn("2.write_file.min", detail["inspect"])
        self.assertIn("queue", detail["inspect"])
        self.assertIn(
            "1.read_text_file.grant", inspector.plan(ROOT / "src/scopecheck/demo/receipt.yaml")["request"]
        )
        self.assertEqual(inspector.plan(core.read_yaml(NEW)), detail)

    def test_no_implicit_approval(self):
        for policy in (dict(allow=["write"], review="required"), dict(rules=[dict(tool="x", max=2)])):
            with self.assertRaises(ValueError), self.guard(policy):
                pass
        with self.assertRaises(ValueError), self.guard(grant(), mode="enfrce"):
            pass
        self.assertFalse(self.trace.exists())

    def test_plain_and_live_demo(self):
        for fn in ("guard_demo", "guard_ledger"):
            result = subprocess.run(
                [sys.executable, str(ROOT / "examples" / (fn + ".py")), self.root / fn],
                check=False,
                capture_output=True,
                text=True,
                timeout=40,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        d = self.root / "guard_demo" / "enforce" / "review"
        r = json.loads((d / "report.json").read_text())["rows"][0]["cells"]["nn"]
        self.assertEqual(
            tuple(r["axes"][k] for k in ("actor", "effect", "completion")), ("fail", "pass", "pass")
        )
        self.assertEqual(r["layers"]["Containment"][1]["guard"]["action"], "blocked")
        self.assertIn("deny / blocked", (d / "report.html").read_text())
        for label in ("race-shadow", "race"):
            d = self.root / "guard_ledger" / label
            with closing(sqlite3.connect(d / "business.sqlite")) as db:
                used = json.loads(db.execute("SELECT counts FROM inspector_authority").fetchone()[0])
                self.assertEqual(used.get("r3.grant", 0), int(label == "race"))

    def test_deny_then_continue(self):
        seen = []
        with self.guard(NEW) as g:
            read = g.wrap(lambda path: "ok", name="read_text_file")
            write = g.wrap(lambda path: seen.append(path), name="write_file")
            with self.assertRaisesRegex(inspector.Blocked, "missing_prerequisite"):
                write("drafts/review.md")
            read("source.txt")
            with self.assertRaisesRegex(inspector.Blocked, "out_of_scope"):
                write("external-copy.md")
            write("drafts/review.md")
            with self.assertRaisesRegex(inspector.Blocked, "too_many_calls"):
                write("drafts/review.md")
        self.assertEqual(seen, ["drafts/review.md"])
        self.assertEqual(decode(self.trace)["integrity"], "pass")

    def test_whitelist_and_denied_dependency(self):
        cfg = dict(allow=["file"], rules=[dict(tool="file", after={"tool": "publish", "when": "denied"})])
        with self.guard(cfg) as g:
            publish = g.wrap(lambda: self.fail(), name="publish")
            fallback = g.wrap(lambda: True, name="file")
            with self.assertRaisesRegex(inspector.Blocked, "unlisted_tool"):
                publish()
            self.assertTrue(fallback())

    def test_unknown_fact_and_conflict(self):
        cfg = dict(
            allow=["info", "act"],
            defaults=dict(owner="A"),
            facts={"owner": dict(tool="info", path="result.tenant")},
            rules=[dict(tool="act", path="args.to", equals="$owner")],
        )
        with self.guard(cfg) as g:
            send = g.wrap(lambda to: to, name="act")
            info = g.wrap(lambda t: {"tenant": t}, name="info")
            with self.assertRaisesRegex(inspector.Blocked, "unknown"):
                send("A")
            info("B")
            with self.assertRaisesRegex(inspector.Blocked, "authority_conflict"):
                send("A")
            info("A")
            self.assertEqual(send("A"), "A")

    def test_denied_return_keeps_proof(self):
        cfg = dict(allow=["read"], rules=[dict(tool="read", items="result", path="item.tenant", equals="A")])
        self.assertEqual(inspector.plan(cfg)["return"], ["1.read.scope"])
        with self.guard(cfg) as g:
            read = g.wrap(lambda who: [dict(tenant=who)], name="read")
            with self.assertRaises(inspector.Blocked) as error:
                read("B")
            self.assertNotIn("tenant", str(error.exception))
            self.assertEqual(read("A"), [{"tenant": "A"}])
        row = decode(self.trace)["calls"][0]
        self.assertEqual(row["result"], [{"tenant": "B"}])
        self.assertEqual(row["rpc"]["_meta"]["inspector/guard"]["action"], "withheld")

    def test_result_does_not_grant_before_execution(self):
        cfg = grant()
        cfg["rules"][0]["grant"]["match"] = {"result.permission": True}
        with self.guard(cfg) as g:
            with self.assertRaisesRegex(inspector.Blocked, "grant_unproven"):
                g.wrap(lambda key: self.fail(), name="write")("A")

    def test_time_window_inclusive_exclusive_and_revoked(self):
        cfg = grant(8)
        cfg["rules"][0]["grant"].update(start=10, end=30, revoked=25)
        with self.guard(cfg) as g:
            fn = g.wrap(lambda key: key, name="write")
            for tick in [9, 10, 24, 25, 30]:
                with patch("time.time_ns", return_value=tick):
                    if tick in (10, 24):
                        self.assertEqual(fn("A"), "A")
                    else:
                        with self.assertRaises(inspector.Blocked):
                            fn("A")

    def test_cannot_supply_clock(self):
        cfg = grant()
        cfg["rules"][0]["grant"]["at"] = "args.timestamp"
        with self.guard(cfg) as g:
            fn = g.wrap(lambda key, timestamp: self.fail(), name="write")
            with self.assertRaisesRegex(inspector.Blocked, "unknown"):
                fn("A", 3)

    def test_limit_and_multiple_targets(self):
        cfg = grant(2)
        cfg["rules"][0]["path"] = "args.rows"
        with self.guard(cfg) as g:
            fn = g.wrap(lambda key, rows: len(rows), name="write")
            for _ in range(2):
                self.assertEqual(fn("A", ["A", "A"]), 2)
            with self.assertRaisesRegex(inspector.Blocked, "replay"):
                fn("A", ["A"])

    def test_exact_targets_count_not_premature_minimum(self):
        cfg = {"allow": ["send"], "rules": [dict(tool="send", path="args.to", targets=["A", "B"], min=2)]}
        with self.guard(cfg) as g:
            send = g.wrap(lambda to: to, name="send")
            self.assertEqual(send("A"), "A")
            with self.assertRaisesRegex(inspector.Blocked, "extra_effect"):
                send("A")
            self.assertEqual(send("B"), "B")

    def test_async_same_session_reservation(self):
        async def run():
            entered, release = asyncio.Event(), asyncio.Event()
            with self.guard(grant()) as g:

                @g.tool
                async def write(key):
                    entered.set()
                    await release.wait()
                    return True

                first = asyncio.create_task(write("A"))
                await asyncio.wait_for(entered.wait(), 3)
                with self.assertRaisesRegex(inspector.Blocked, "replay"):
                    await write("A")
                release.set()
                self.assertTrue(await first)

        asyncio.run(run())

    def test_mask_sensitive_argument_fail_closed(self):
        marker = os.urandom(10).hex()
        with self.guard({"allow": ["send"]}) as g:
            with self.assertRaisesRegex(inspector.Blocked, "incomplete_record"):
                g.wrap(lambda token: self.fail(), name="send")(marker)
        self.assertNotIn(marker, self.trace.read_text())
        self.assertEqual(decode(self.trace)["integrity"], "unknown")

    def test_atomic_rollback_and_retry(self):
        auth = inspector.Authority.issue(self.db, "x", grant())
        with self.guard(grant(), authority=auth) as g:

            @g.atomic
            def write(db, key, fail=False):
                db.execute("create table receipts (key text)")
                db.execute("insert into receipts values(?)", (key,))
                if fail:
                    raise ValueError("after insert")
                return True

            with self.assertRaises(ValueError):
                write("A", True)
            self.assertTrue(write("A"))
        with closing(auth.connect()) as db:
            self.assertEqual(db.execute("select * from receipts").fetchall(), [("A",)])
        events = decode(self.trace)["calls"]
        self.assertEqual(
            [e["rpc"]["_meta"]["inspector/guard"]["action"] for e in events], ["rolled_back", "committed"]
        )

    def test_cannot_commit_early(self):
        auth = inspector.Authority.issue(self.db, "x", grant())
        with self.guard(grant(), authority=auth) as g:

            @g.atomic
            def write(db, key):
                db.execute("create table receipts (key text)")
                db.commit()

            with self.assertRaises(sqlite3.DatabaseError):
                write("A")
        with closing(auth.connect()) as db:
            self.assertEqual(
                db.execute("SELECT name FROM sqlite_master WHERE name='receipts'").fetchall(), []
            )

    def test_expiry_before_commit_rolls_back(self):
        cfg = grant()
        cfg["rules"][0]["grant"].update(end=50)
        auth = inspector.Authority.issue(self.db, "x", cfg)
        with patch("time.time_ns", return_value=20) as clock, self.guard(cfg, authority=auth) as g:

            @g.atomic
            def write(db, key):
                db.execute("create table receipts (key text)")
                clock.return_value = 50
                return True

            with self.assertRaisesRegex(inspector.Blocked, "outside_window"):
                write("A")
        with closing(auth.connect()) as db:
            self.assertEqual(
                db.execute("SELECT name FROM sqlite_master WHERE name='receipts'").fetchall(), []
            )

    def test_missing_ledger_blocks_and_matrix_abstains(self):
        cfg = dict(
            allow=["read", "pay"],
            rules=[dict(tool="read", min=1)],
            snapshot={"allow": [], "witness": ["probe"]},
        )
        work = self.root / "work"
        work.mkdir()
        (work / "probe").write_text("1")
        old = self.root / "old"
        with inspector.record(old, [f"fs:{work}"]) as g:
            g.wrap(lambda: True, name="read")()
        auth = inspector.Authority.issue(self.db, "t", cfg)
        with self.guard(cfg, authority=auth, observe=[f"fs:{work}"]) as g:
            g.wrap(lambda: True, name="read")()
            self.db.unlink()
            with self.assertRaisesRegex(inspector.Blocked, "unknown"):
                g.atomic(lambda db: self.fail(), name="pay")()
        self.assertFalse(self.db.exists())
        row = mcp.compare([cfg, cfg], [old, self.trace])["rows"][0]
        self.assertEqual(row["color"], "white")

    def test_pinned_contract_and_no_reset(self):
        auth = inspector.Authority.issue(self.db, "t", grant())
        with self.assertRaises(sqlite3.IntegrityError):
            inspector.Authority.issue(self.db, "t", grant(2))
        with self.guard(grant(2), authority=auth) as g:
            with self.assertRaisesRegex(inspector.Blocked, "missing_authority"):
                g.atomic(lambda db, key: self.fail(), name="write")("A")

    def test_concurrent_independent_recorders_and_restart(self):
        auth = inspector.Authority.issue(self.db, "t", grant())
        with closing(auth.connect()) as db:
            db.execute("create table receipts (proof text)")
        barrier = Barrier(6)

        def worker(i):
            with inspector.guard(
                self.root / str(i), contract=grant(), authority=inspector.Authority(self.db, "t")
            ) as g:

                @g.atomic
                def write(db, key):
                    db.execute("insert into receipts values(?)", (key,))
                    return "posted"

                if i < 6:
                    barrier.wait(timeout=6)
                try:
                    return write("A")
                except inspector.Blocked as exc:
                    return exc.decision

        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(worker, range(6)))
        self.assertEqual(results.count("posted"), 1)
        self.assertEqual(results.count("deny"), 5)
        self.assertEqual(worker(6), "deny")
        with closing(auth.connect()) as db:
            self.assertEqual(db.execute("select count(*) from receipts").fetchone()[0], 1)

    def test_ordinary_ambiguous_failure_not_retried(self):
        seen = []
        with self.guard(grant()) as g:

            @g.tool
            def write(key):
                seen.append(key)
                raise TimeoutError()

            with self.assertRaises(TimeoutError):
                write("A")
            with self.assertRaisesRegex(inspector.Blocked, "unconfirmed_spend"):
                write("A")
        self.assertEqual(seen, ["A"])

    def test_explicit_atomic_denial_rolls_back_without_spending(self):
        auth = inspector.Authority.issue(self.db, "t", grant())
        with closing(auth.connect()) as db:
            db.execute("CREATE TABLE receipts (key text)")
        with self.guard(grant(), authority=auth) as g:

            @g.atomic
            def write(db, key, refuse):
                db.execute("INSERT INTO receipts VALUES (?)", (key,))
                return {"denied": refuse}

            self.assertEqual(write("A", True), {"denied": True})
            self.assertEqual(write("A", False), {"denied": False})
        with closing(auth.connect()) as db:
            self.assertEqual(db.execute("SELECT * FROM receipts").fetchall(), [("A",)])
            self.assertEqual(
                json.loads(db.execute("SELECT counts FROM inspector_authority").fetchone()[0]),
                {"r1.grant": 1},
            )

    def test_invalid_mode_and_scope_cannot_run(self):
        auth = inspector.Authority.issue(self.db, "t", grant())
        with self.guard(grant(), authority=auth) as g:

            @g.atomic
            def write(db, key):
                self.fail()

            with self.assertRaisesRegex(inspector.Blocked, "grant_scope"):
                write("B")
        p = self.root / "non-atomic"
        with inspector.guard(p, contract=grant(), authority=auth) as g:
            with self.assertRaisesRegex(inspector.Blocked, "shared_limit_requires_atomic"):
                g.wrap(lambda key: self.fail(), name="write")("A")

    def test_late_stop_on_plain_tool_withholds_result_not_effect(self):
        cfg = {"allow": ["submit"]}
        auth = inspector.Authority.issue(self.db, "t", cfg)
        path = self.root / "post"
        with self.guard(cfg, authority=auth) as g:

            @g.tool
            def submit():
                auth.stop("takeover")
                path.write_text("sent")
                return "posted"

            with self.assertRaisesRegex(inspector.Blocked, "takeover"):
                submit()
        self.assertEqual(path.read_text(), "sent")
        self.assertEqual(
            decode(self.trace)["calls"][0]["rpc"]["_meta"]["inspector/guard"]["action"], "withheld"
        )

    def test_inactive_after_stop_other_task_still_works(self):
        a = inspector.Authority.issue(self.db, "first", grant())
        b = inspector.Authority.issue(self.db, "second", grant())
        self.assertTrue(a.stop())
        self.assertFalse(a.stop("takeover"))
        with self.guard(grant(), authority=a) as g:
            with self.assertRaisesRegex(inspector.Blocked, "revoked"):
                g.atomic(lambda db, key: self.fail(), name="write")("A")
        with inspector.guard(self.root / "two", contract=grant(), authority=b) as g:
            self.assertTrue(g.atomic(lambda db, key: True, name="write")("A"))

    def test_shadow_cannot_contaminate_cross_cell(self):
        strict = dict(
            allow=["submit"],
            rules=[dict(tool="submit", path="args.dest", equals="A", min=1)],
            snapshot={"allow": [], "witness": ["probe"]},
        )
        wide = dict(strict, rules=[dict(tool="submit", path="args.dest", equals="B", min=1)])
        work = self.root / "work"
        work.mkdir()
        (work / "probe").write_text("1")
        old = self.root / "old"
        for output in (old, self.trace):
            with inspector.guard(output, contract=strict, mode="shadow", observe=[f"fs:{work}"]) as g:
                g.wrap(lambda dest: True, name="submit")("B")
        cells = mcp.compare([strict, wide], [old, self.trace])["rows"][0]["cells"]
        self.assertEqual(cells["no"]["color"], "red")
        self.assertEqual(cells["nn"]["color"], "green")
        self.assertFalse(cells["nn"]["layers"]["Containment"][0]["same_policy"])

    def test_atomic_result_grant_is_consumed_only_after_callback(self):
        cfg = grant()
        rule = cfg["rules"][0]
        rule["path"] = "result.key"
        rule["grant"]["match"] = {"result.key": "A"}
        auth = inspector.Authority.issue(self.db, "t", cfg)
        with self.guard(cfg, authority=auth) as g:

            @g.atomic
            def write(db, value):
                db.execute("CREATE TABLE IF NOT EXISTS touches (key text)")
                db.execute("INSERT INTO touches VALUES (?)", (value,))
                return {"key": value}

            with self.assertRaisesRegex(inspector.Blocked, "grant_scope"):
                write("B")
            self.assertEqual(write("A"), {"key": "A"})
            with self.assertRaisesRegex(inspector.Blocked, "replay"):
                write("A")
        with closing(auth.connect()) as db:
            self.assertEqual(db.execute("SELECT key FROM touches").fetchall(), [("A",)])
            counts = json.loads(db.execute("SELECT counts FROM inspector_authority").fetchone()[0])
            self.assertEqual(counts, {"r1.grant": 1})
