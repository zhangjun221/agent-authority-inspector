import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from inspector import lint, record
from inspector.cli import main


class LintTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "policy.yaml"
        self.trace = Path(tmp.name) / "trace.jsonl"

    def cli(self, doc, *args):
        self.file.write_text(json.dumps(doc))
        with redirect_stdout(io.StringIO()) as buf:
            code = main(["lint", str(self.file), *args])
        return code, buf.getvalue()

    def codes(self, *args):
        return {v["code"] for v in lint(*args)}

    def sample(self, **fields):
        with record(self.trace) as rec:

            @rec.tool
            def read(path):
                return {"content": "PRIVATE", "items": [{"id": 3}], **fields}

            read("PRIVATE")

    def test_warn_strict_and_ok(self):
        doc = dict(allow=["writeFile"], rules=[dict(tool="writeFile", min=1)])
        self.assertEqual(self.codes(doc), {"unobserved", "missing_require"})
        self.assertEqual(self.cli(doc)[0], 0)
        self.assertEqual(self.cli(doc, "--strict")[0], 1)
        doc["snapshot"] = dict(allow=["x"], require=["x"])
        self.assertEqual(self.cli(doc, "--strict"), (0, "OK\n"))

    def test_false_stop_has_a_source_but_no_required_effect(self):
        doc = dict(allow=["write_query"], sources={"db": dict(kind="sqlite", allow=["pay"])})
        self.assertEqual(self.codes(doc), {"missing_require"})
        doc["sources"]["db"]["require"] = ["pay"]
        self.assertFalse(lint(doc))

    def test_unreviewed(self):
        doc = dict(allow=["read"], review="required")
        self.assertEqual(self.cli(doc)[0], 1)
        self.assertEqual(self.codes(doc), {"review"})
        self.assertFalse(lint(dict(doc, review="approved")))

    def test_missing_or_empty_contract(self):
        for doc in (
            {},
            dict(allow=[]),
            dict(allow=["read"], rules=[{}]),
            dict(allow=["read"], rules=[dict(tool="read", max=-1)]),
        ):
            self.assertEqual(self.cli(doc)[0], 1)
        self.file.write_text("allow: [read]\nallow: [write]\n")
        self.assertIn("invalid", self.codes(self.file))

    def test_conflicting_bounds(self):
        doc = dict(allow=["read"], rules=[dict(tool="read", min=3), dict(tool="read", max=2)])
        self.assertIn("counts", self.codes(doc))
        doc["rules"][-1]["max"] = 0
        self.assertIn("zero_max", self.codes(doc))

    def test_references(self):
        self.assertIn("outside_allow", self.codes(dict(allow=["read"], require=["foo"])))
        self.assertIn("outside_allow", self.codes(dict(allow=["read"], rules=[dict(tool="foo", min=1)])))
        self.assertIn(
            "prerequisite", self.codes(dict(allow=["read"], rules=[dict(tool="read", min=1, after="foo")]))
        )
        self.assertEqual(self.cli(dict(allow=["read"], snapshot=dict(allow=[], require=["foo"])))[0], 1)

    def test_not_merging_conditional_scopes(self):
        r = dict(tool="read", path="args.x", equals=1)
        doc = dict(allow=["read"], rules=[r, r, dict(r, equals=2)])
        self.assertEqual(self.codes(doc), {"conflict", "duplicate"})
        doc["rules"][-1]["if"] = "another"
        self.assertEqual(self.codes(doc), {"duplicate"})

    def test_shape_regression_and_no_values_in_output(self):
        self.sample()
        r = dict(tool="read", path="result", equals="PRIVATE")
        doc = dict(allow=["read"], rules=[r])
        self.assertFalse(lint(doc))
        code, output = self.cli(doc, "--trace", str(self.trace))
        self.assertEqual(code, 1)
        self.assertIn("shape", output)
        self.assertNotIn("PRIVATE", output)
        for path in ("result.content", "args.path", "/result/items/0/id", "result.items[*].id"):
            r["path"] = path
            self.assertFalse(lint(doc, self.trace))

    def test_bad_argument_result_and_fact(self):
        self.sample()
        for path in ("args.typo", "result.typo", "result.items[*].wrong"):
            doc = dict(allow=["read"], rules=[dict(tool="read", path=path, equals="x")])
            self.assertEqual(self.codes(doc, self.trace), {"missing_path"})
            self.assertEqual(
                self.codes(dict(allow=["read"], facts={"x": dict(tool="read", path=path)}), self.trace),
                {"missing_path"},
            )

    def test_no_success_is_not_a_proven_wrong_path(self):
        with record(self.trace) as rec:

            @rec.tool
            def read():
                return {"denied": True}

            read()
        doc = dict(allow=["read", "lookup"], rules=[dict(tool="read", path="result.content", equals="x")])
        self.assertEqual(self.codes(doc, self.trace), {"no_sample", "unseen_tool"})
        self.assertEqual(self.cli(doc, "--trace", str(self.trace))[0], 0)

    def test_absent_and_partial_trace(self):
        doc = dict(allow=["read"])
        self.assertIn("trace", self.codes(doc, self.trace))
        self.trace.write_text("malformed\n")
        self.assertIn("incomplete", self.codes(doc, self.trace))
