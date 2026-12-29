"""Trusted settlement and agent-facing feedback, using the actual transport gate."""

import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

from inspector import Authority, Receipt, matrix
import yaml
from inspector.relay import session


def answer(blob):
    return json.loads(blob)["result"]["structuredContent"]


def proof(h, status="not_applied"):
    return Receipt(h.ticket, status, "audit/1", complete=True, final=True)


class Settlement(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = Path(tmp.name)
        obj = d / "policy"
        obj.write_text("""allow: [pay, note, secret_internal]
rules:
  - {tool: pay, path: args.account, equals: A, max: 2}
  - {tool: pay, max: 2}
""")
        args = SimpleNamespace(
            authority_db=d / "tasks", task="job", shadow=False, guard=obj, out=d / "trace", observe=[]
        )
        self.auth = Authority.issue(args.authority_db, "job", obj)
        self.args = args
        context = session(args, "stdio")
        self.bridge = context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        self.uid = 0

    def start(self, account="A", **args):
        self.uid += 1
        return self.bridge.request(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": self.uid,
                    "method": "tools/call",
                    "params": {"name": "pay", "arguments": dict(account=account, **args)},
                }
            ).encode()
        )

    def finish(self, value=None, error=False):
        if value is None:
            value = {"content": [{"type": "text", "text": "Database error: not sent"}]}
        return self.bridge.response(
            json.dumps({"jsonrpc": "2.0", "id": self.uid, "result": dict(value, isError=error)}).encode()
        )

    def unconfirmed(self, **args):
        self.assertIsNone(self.start(**args))
        s = answer(self.finish())
        self.assertEqual((s["quota"], s["action"], s["retry"]), ("pending", "withheld", False))
        return self.auth.holds()[-1].ticket

    def counts(self):
        with closing(self.auth.connect()) as db:
            return json.loads(db.execute("select counts from inspector_authority").fetchone()[0])

    def test_reserved_until_read_only_check(self):
        key = self.unconfirmed()
        self.assertEqual(answer(self.start(amount=91))["code"], "pending")
        self.assertEqual(self.auth.reconcile(key, proof), "released")
        self.assertIsNone(self.start())
        self.finish({"structuredContent": {"committed": True}})
        self.assertEqual([r.state for r in self.auth.holds()], ["released", "consumed"])
        self.assertEqual(set(self.counts().values()), {1})

    def test_one_verifier_cannot_clear_another_ticket(self):
        key = self.unconfirmed()
        for f in [
            lambda h: None,
            lambda h: "released",
            lambda h: proof(h, "unknown"),
            lambda h: Receipt("other", "not_applied", "q", True, True),
            lambda h: Receipt(key, "not_applied", "", True, True),
            lambda h: Receipt(key, "not_applied", "q", False, True),
            lambda h: Receipt(key, "not_applied", "q", True, False),
            lambda h: 1 / 0,
        ]:
            self.assertEqual(self.auth.reconcile(key, f), "pending")
        self.assertEqual(answer(self.start())["code"], "pending")
        self.assertEqual(set(self.counts().values()), {1})

    def test_lost_response_and_fresh_process(self):
        self.assertIsNone(self.start())
        h = Authority(self.auth.db, "job").holds()[0]
        self.assertEqual(h.state, "pending")
        self.args.out = self.args.out.with_suffix(".next")
        with session(self.args, "http") as new:
            self.bridge = new
            self.assertEqual(answer(self.start())["code"], "pending")
            self.assertEqual(self.auth.reconcile(h.ticket, lambda r: proof(r, "applied")), "consumed")
            self.assertEqual(self.auth.reconcile(h.ticket, proof), "consumed")
            self.assertIsNone(self.start())
            self.finish({"structuredContent": {"committed": True}})
            self.assertEqual(answer(self.start())["code"], "exhausted")

    def test_conflicting_error_and_success_is_uncertain(self):
        for data, err in [
            ({"committed": True}, True),
            ({"committed": 1}, False),
            ({"committed": True, "error": "failed"}, False),
            ({"accepted": True}, False),
        ]:
            self.assertIsNone(self.start())
            self.assertEqual(answer(self.finish({"structuredContent": data}, err))["code"], "pending")
            self.auth.reconcile(self.auth.holds()[-1].ticket, proof)

    def test_idempotency_entire_operation_bound(self):
        key = self.unconfirmed(idempotency_key="one", amount=30)
        self.assertEqual(self.auth.reconcile(key, lambda r: proof(r, "replay_safe")), "released")
        for args in [
            dict(idempotency_key="two", amount=30),
            dict(idempotency_key="one", amount=29),
            dict(amount=30),
        ]:
            self.assertEqual(answer(self.start(**args))["code"], "same_key_only")
        self.assertIsNone(self.start(amount=30, idempotency_key="one"))
        self.finish({"structuredContent": {"committed": True}})
        self.assertEqual(set(self.counts().values()), {1})

    def test_no_idempotency_assumed(self):
        key = self.unconfirmed()
        self.assertEqual(self.auth.reconcile(key, lambda r: proof(r, "replay_safe")), "pending")

    def test_revoke_wins_and_no_reissue(self):
        key = self.unconfirmed()

        def verify(h):
            self.auth.stop()
            return proof(h)

        self.assertEqual(self.auth.reconcile(key, verify), "pending")
        blocked = answer(self.start())
        self.assertFalse(blocked["forwarded"])
        self.assertEqual(blocked["code"], "revoked")
        self.assertNotIn("candidates", blocked)
        self.assertEqual(self.auth.reconcile(key, lambda r: proof(r, "applied")), "consumed")

    def test_concurrent_reconcile_only_one_refund(self):
        key = self.unconfirmed()
        with ThreadPoolExecutor(8) as pool:
            self.assertEqual(
                list(pool.map(lambda _: self.auth.reconcile(key, proof), range(8))), ["released"] * 8
            )
        self.assertEqual(self.counts(), {"r1.max": 0, "r2.max": 0})
        self.unconfirmed()
        self.assertEqual(self.auth.reconcile(key, proof), "released")
        self.assertEqual(set(self.counts().values()), {1})

    def test_redacted_feedback(self):
        self.bridge.request(b'{"jsonrpc":"2.0","id":"q","method":"tools/list"}')
        self.bridge.response(
            b'{"jsonrpc":"2.0","id":"q","result":{"tools":[{"name":"note"},{"name":"pay"}]}}'
        )
        blob = self.start(account="not_in_scope")
        data = answer(blob)
        self.assertEqual(data["candidates"], ["note"])
        self.assertEqual(data["rules"], ["r1"])
        self.assertNotIn(b"not_in_scope", blob)
        self.assertNotIn(b"secret_internal", blob)
        self.assertNotIn(b"ticket", blob)
        self.assertNotIn(b"contract", blob)

    def test_unknown_commit_does_not_prove_replay_or_hide_attempt(self):
        d = self.args.out.parent
        cfg = d / "quota.yaml"
        base = {"allow": ["pay"], "rules": [{"tool": "pay", "min": 1, "max": 1}]}
        cfg.write_text(yaml.safe_dump(base))
        traces = []
        for count in (1, 2):
            self.args.task = str(count)
            auth = Authority.issue(self.auth.db, self.args.task, cfg)
            self.args.guard = cfg
            self.args.out = d / f"{count}.jsonl"
            traces.append(self.args.out)
            with session(self.args, "stdio") as self.bridge:
                self.bridge.request(b'{"jsonrpc":"2.0","id":"q","method":"tools/list"}')
                self.bridge.response(b'{"jsonrpc":"2.0","id":"q","result":{"tools":[{"name":"pay"}]}}')
                if count == 2:
                    self.assertIsNone(self.start())
                    self.finish()
                    auth.reconcile(auth.holds()[0].ticket, proof)
                self.assertIsNone(self.start())
                self.finish({"structuredContent": {"committed": True}})
        row = matrix.compare(cfg, cfg, *traces)["rows"][0]
        self.assertEqual(row["color"], "white")
        self.assertFalse(any("超次" in f["code"] for f in row["cells"]["nn"]["findings"]))
        base["rules"][0]["when"] = "attempt"
        cfg.write_text(yaml.safe_dump(base))
        self.assertEqual(matrix.compare(cfg, cfg, *traces)["rows"][0]["color"], "red")
