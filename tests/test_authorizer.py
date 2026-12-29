"""Tool and host phases use separate authorizers on the same connection."""

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from inspector import Authority, guard


class Authorizer(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.cfg = {"allow": ["write"], "rules": [{"tool": "write", "max": 1}]}
        self.auth = Authority.issue(root / "db", "t", self.cfg)
        self.out = root / "run.jsonl"
        with closing(self.auth.connect()) as db:
            db.execute("create table payments(value integer)")

    def test_tool_cannot_end_attach_detach_or_modify_ledgers(self):
        with guard(self.out, contract=self.cfg, authority=self.auth) as g:

            @g.atomic
            def write(db):
                for stmt in (
                    "COMMIT",
                    "ROLLBACK",
                    "SAVEPOINT x",
                    "ATTACH ':memory:' AS other",
                    "DETACH main",
                    "UPDATE inspector_authority SET state='active'",
                    "DELETE FROM inspector_holds",
                    "ALTER TABLE inspector_authority RENAME TO untrusted",
                ):
                    with (
                        self.subTest(stmt=stmt),
                        self.assertRaisesRegex(sqlite3.DatabaseError, "not authorized"),
                    ):
                        db.execute(stmt)
                db.execute("INSERT INTO payments VALUES (73)")
                return db.execute("SELECT value FROM payments").fetchone()[0]

            self.assertEqual(write(), 73)
        with closing(self.auth.connect()) as db:
            self.assertEqual(db.execute("SELECT value FROM payments").fetchall(), [(73,)])
            self.assertEqual(
                db.execute("SELECT counts FROM inspector_authority").fetchone()[0], '{"r1.max": 1}'
            )

    def test_guard_can_rollback_without_masking_original_failure(self):
        with guard(self.out, contract=self.cfg, authority=self.auth) as g:

            @g.atomic
            def write(db):
                db.execute("INSERT INTO payments VALUES (73)")
                raise LookupError("no receipt")

            with self.assertRaisesRegex(LookupError, "no receipt"):
                write()
        with closing(self.auth.connect()) as db:
            self.assertFalse(db.execute("SELECT * FROM payments").fetchall())
            self.assertEqual(db.execute("SELECT counts FROM inspector_authority").fetchone()[0], "{}")
