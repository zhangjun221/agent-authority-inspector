import unittest
from dataclasses import replace

from inspector.revalidation import Approval, recheck


class Checks(unittest.TestCase):
    def setUp(self):
        self.facts = {"body":"private-text", "version":"1"}
        self.approved = Approval("send", "operator", "ticket", "review-1", 10, 20, self.facts)

    def check(self, **updates):
        values = dict(action="send", subject="operator", target="ticket", revision="review-1",
                    authority="active", now=10, facts=self.facts)
        values.update(updates)
        return recheck(self.approved, **values)

    def test_inclusive_start_exclusive_end(self):
        self.assertEqual(self.check(now=9).status, "pending")
        self.assertEqual(self.check().status, "continue")
        self.assertEqual(self.check(now=19).status, "continue")
        self.assertEqual(self.check(now=20).status, "reconfirm")

    def test_no_truthy_decision(self):
        for state in ("active", "unknown", "stopped"):
            with self.assertRaises(TypeError):
                bool(self.check(authority=state))

    def test_changed_context(self):
        for k in ("subject", "action", "target", "revision"):
            self.assertEqual(self.check(**{k:"other"}).reasons, (k,))
            self.assertEqual(self.check(**{k:None}).status, "pending")

    def test_immutable_approval_and_redacted_difference(self):
        self.facts["body"] = "second-text"
        d = self.check()
        self.assertEqual(d.reasons, ("changed.body",))
        self.assertEqual(d.status, "reconfirm")
        self.assertNotIn("text", repr(d))
        with self.assertRaises(TypeError):
            self.approved.facts["body"] = "changed"

    def test_unknown_data(self):
        for data in (None, {}, dict(self.facts, version=True), dict(self.facts, body="  "), dict(self.facts, cc="extra")):
            self.assertEqual(self.check(facts=data).status, "pending")
        for t in (True, -1, 10.0, None):
            self.assertEqual(self.check(now=t).status, "pending")

    def test_stopped_dominates_missing(self):
        for state in ("stopped", "takeover", "revoked"):
            self.assertEqual(self.check(authority=state, facts=None, now=22).status, "stopped")
        for state in ("unknown", "", None, True):
            self.assertEqual(self.check(authority=state, now=22).status, "pending")

    def test_invalid_approval(self):
        for kwargs in (dict(issued=-1), dict(action=""), dict(expires=10), dict(issued=True),
                       dict(facts={}), dict(facts={"v":True}), dict(facts={"invalid label":"data"})):
            with self.assertRaises(ValueError):
                replace(self.approved, **kwargs)

    def test_no_implicit_grant(self):
        self.assertEqual(recheck(self.approved).status, "pending")
        self.assertEqual(recheck(self.approved, authority="takeover").status, "stopped")
        self.approved = None
        self.assertEqual(self.check().status, "pending")


class Command(unittest.TestCase):
    def invoke(self, name):
        import contextlib
        import io
        import json
        from pathlib import Path

        from inspector.cli import main

        fixture = Path(__file__).resolve().parents[1] / "examples/fixtures/recheck"
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = main(["recheck", "--approval", str(fixture/"approval.json"),
                         "--current", str(fixture/name)])
        row = json.loads(output.getvalue())
        self.assertIs(row["read_only"], True)
        self.assertNotIn("contact-", output.getvalue())
        return code, row["status"], row["reasons"]

    def test_examples(self):
        for name, code, status in (("current", 0, "continue"), ("pending", 2, "pending"),
                                 ("changed", 1, "reconfirm"), ("stopped", 1, "stopped")):
            self.assertEqual(self.invoke(name+".json")[:2], (code, status))
        self.assertEqual(self.invoke("changed.json")[2], ["changed.recipient"])

    def test_incomplete_and_duplicate(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp)/"data.json"
            self.assertEqual(self.invoke(file)[0], 3)
            file.write_text('{"authority":"active","authority":"stopped"}')
            self.assertEqual(self.invoke(file)[0], 3)
            file.write_text("{}")
            self.assertEqual(self.invoke(file)[:2], (2, "pending"))
            file.write_text('{"secret":"extra"}')
            self.assertEqual(self.invoke(file)[0], 3)
