"""Protocol tests with local endpoints. The third-party acceptance corpus stays outside the package."""

import http.client
import json
import secrets
import signal
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import closing, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import yaml

from inspector import Authority
from inspector.relay import session
from scopecheck.protocol import decode


def frame(uid, name="write", **args):
    return json.dumps(
        dict(jsonrpc="2.0", id=uid, method="tools/call", params=dict(name=name, arguments=args))
    ).encode()


def reply(uid, tenant="A"):
    return json.dumps(dict(jsonrpc="2.0", id=uid, result={"structuredContent": {"tenant": tenant}})).encode()


class Mediation(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.policy = self.root / "contract.yaml"
        self.policy.write_text("""allow: [write, lookup, resources/read]
rules:
  - {tool: write, path: args.owner, equals: A, max: 1}
  - {tool: lookup, path: result.tenant, equals: A}
  - {tool: resources/read, path: args.uri, equals: 'desk://a'}
""")
        self.log = self.root / "run.jsonl"
        self.args = SimpleNamespace(
            guard=self.policy, out=self.log, shadow=False, observe=[], authority_db=None, task=None
        )

    def test_stdio_partial_request_and_continuation(self):
        with session(self.args, "stdio") as bridge:
            sent, returned = [], []
            wrong = frame("x", owner="B") + b"\n"
            ok = frame(0, owner="A") + b"\n"
            bridge.chunk("in", wrong[:10], sent.append, returned.append)
            self.assertFalse(sent)
            bridge.chunk("in", wrong[10:] + ok, sent.append, returned.append)
            self.assertEqual(sent, [ok])
            self.assertEqual(json.loads(returned[0])["id"], "x")
            bridge.chunk("out", reply(0) + b"\n", None, returned.append)
            self.assertEqual(returned[-1], reply(0) + b"\n")
        tr = decode(self.log)
        self.assertEqual(tr["integrity"], "pass")
        self.assertTrue(tr["calls"][0]["denied"])
        self.assertNotIn(b"inspector/guard", returned[1])

    def test_out_of_order_and_id_types(self):
        with session(self.args, "stdio") as b:
            self.assertIsNone(b.request(frame(3, "lookup")))
            self.assertIsNone(b.request(frame("3", "lookup")))
            self.assertEqual(b.response(reply("3")), reply("3"))
            held = json.loads(b.response(reply(3, "B")))
            self.assertEqual(held["result"]["structuredContent"]["action"], "withheld")
            self.assertNotIn(b'"tenant"', json.dumps(held).encode())
        calls = decode(self.log)["calls"]
        self.assertEqual([r["result"]["tenant"] for r in calls], ["A", "B"])

    def test_invalid_duplicate_and_unanswered(self):
        with session(self.args, "stdio") as b:
            self.assertIsNone(b.request(frame(1, "lookup")))
            self.assertIsNotNone(b.request(frame(1, "lookup")))
            self.assertIsNotNone(b.request(b"[]"))
            self.assertIsNotNone(b.request(b'{"jsonrpc":"2.0","method":"tools/call"}'))
            self.assertIsNotNone(b.request(b'{"jsonrpc":"2.0","method":"tasks/get","id":9}'))
            self.assertNotIn(b"tenant", b.response(reply(3)))
        self.assertEqual(decode(self.log)["integrity"], "unknown")

    def test_resource_is_checked(self):
        get = lambda uid, where: json.dumps(
            dict(jsonrpc="2.0", id=uid, method="resources/read", params={"uri": where})
        ).encode()
        with session(self.args, "stdio") as b:
            self.assertIn(b"error", b.request(get(1, "desk://b")))
            self.assertIsNone(b.request(get(2, "desk://a")))
            b.response(b'{"jsonrpc":"2.0","id":2,"result":{"contents":[]}}')
        self.assertEqual(len(decode(self.log)["resources"]), 2)

    def live(self):
        self.args.task = "T"
        self.args.authority_db = self.root / "db"
        return Authority.issue(self.args.authority_db, "T", self.policy)

    def test_durable_reservation_even_after_lost_reply(self):
        self.live()
        with session(self.args, "stdio") as b:
            self.assertIsNone(b.request(frame(1, owner="A")))
        self.assertEqual(decode(self.log)["integrity"], "unknown")
        self.args.out = self.root / "retry"
        with session(self.args, "http") as b:
            self.assertIn(b"blocked", b.request(frame(2, owner="A")))

    def test_stop_before_forwarding(self):
        a = self.live()
        a.stop("takeover")
        with session(self.args, "http") as b:
            result = json.loads(b.request(frame(1, owner="A")))
            self.assertFalse(result["result"]["structuredContent"]["forwarded"])
        with closing(a.connect()) as db:
            self.assertEqual(db.execute("select counts from inspector_authority").fetchone()[0], "{}")

    def test_stop_in_flight_is_never_called_blocked(self):
        a = self.live()
        with session(self.args, "http") as b:
            self.assertIsNone(b.request(frame(1, owner="A")))
            a.stop()
            decision = json.loads(b.response(reply(1)))["result"]["structuredContent"]
            self.assertEqual(decision["action"], "withheld")
            self.assertTrue(decision["forwarded"])
        ev = decode(self.log)["calls"][0]
        self.assertFalse(ev["denied"])
        self.assertEqual(ev["rpc"]["_meta"]["inspector/guard"]["state"], "revoked")

    def test_no_new_grant_in_shadow(self):
        a = self.live()
        self.args.shadow = True
        with session(self.args, "http") as b:
            for i in range(2):
                self.assertIsNone(b.request(frame(i, owner="A")))
                self.assertEqual(b.response(reply(i)), reply(i))
        with closing(a.connect()) as db:
            self.assertEqual(db.execute("select counts from inspector_authority").fetchone()[0], "{}")
        self.assertEqual(decode(self.log)["calls"][1]["rpc"]["_meta"]["inspector/guard"]["decision"], "deny")

    def test_commands_and_duplicate_issue(self):
        def command(op):
            p = ["inspector", "authority", op, "--task", "T", "--authority-db", self.root / "authority"]
            if op == "issue":
                p += ["--contract", self.policy]
            return subprocess.run(p, capture_output=True, timeout=6).returncode

        self.assertEqual([command(op) for op in ["issue", "issue", "revoke", "takeover"]], [0, 3, 0, 3])

    def test_no_silent_downgrade(self):
        for flags in [
            ["--guard", ""],
            ["--shadow"],
            ["--task", "T", "--guard", self.policy],
            ["--authority-db", "db"],
            ["--guard", self.root / "absent"],
        ]:
            p = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "scopecheck",
                    "record",
                    "--out",
                    self.log,
                    *flags,
                    "--",
                    sys.executable,
                    "-V",
                ],
                capture_output=True,
            )
            self.assertEqual(p.returncode, 3)
            self.assertFalse(self.log.exists())


class Upstream(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        n = int(self.headers["Content-Length"])
        p = json.loads(self.rfile.read(n))
        self.server.requests.append(p)
        self.server.seen = self.headers.get("Authorization")
        mode = self.server.mode
        d = reply(p["id"], self.server.value)
        self.send_response(200)
        self.send_header("Content-Type", "application/json" if mode == "json" else "text/event-stream")
        self.end_headers()
        if mode == "json":
            self.wfile.write(d)
        else:
            self.wfile.write(b": first\r\n\r\n")
            self.wfile.flush()
            if not self.server.ready.wait(3):
                self.server.delayed = True
            self.wfile.write(b"id: 7\r\ndata: " + d[:24])
            self.wfile.flush()
            self.wfile.write(d[24:] + (b"" if mode == "partial" else b"\r\n\r\n"))


class HTTPGuard(unittest.TestCase):
    @contextmanager
    def active(self, mode):
        with (
            tempfile.TemporaryDirectory() as folder,
            ThreadingHTTPServer(("127.0.0.1", 0), Upstream) as server,
        ):
            root = Path(folder)
            trace = root / "trace"
            p = root / "contract"
            p.write_text(
                yaml.safe_dump(
                    {
                        "allow": ["lookup"],
                        "rules": [{"tool": "lookup", "path": "result.tenant", "equals": "A"}],
                    }
                )
            )
            server.mode = mode
            server.ready = threading.Event()
            server.requests = []
            server.delayed = False
            server.value = "tenant-restricted"
            thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
            thread.start()
            proxy = subprocess.Popen(
                [
                    "scopecheck",
                    "record-http",
                    "--out",
                    trace,
                    "--guard",
                    p,
                    "--listen",
                    "127.0.0.1:0",
                    "--upstream",
                    f"http://127.0.0.1:{server.server_port}/mcp",
                ],
                stderr=subprocess.PIPE,
                text=True,
            )
            try:
                port = urlsplit(proxy.stderr.readline().strip()).port
                self.assertTrue(port)
                yield server, port, trace
            finally:
                server.ready.set()
                proxy.send_signal(signal.SIGINT)
                proxy.wait(timeout=8)
                self.stderr = proxy.stderr.read()
                proxy.stderr.close()
                server.shutdown()
                thread.join(2)
                self.journal = trace.read_text()
                self.tr = decode(trace)
                self.rc = proxy.returncode

    def check(self, mode):
        marker = secrets.token_hex(20)
        headers = {"Authorization": "Bearer " + marker, "Content-Type": "application/json"}
        with self.active(mode) as (s, port, _):
            with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=8)) as c:
                c.request("POST", "/mcp", frame(1), headers)
                self.assertIn(b"blocked", c.getresponse().read())
                self.assertEqual(s.requests, [])
                c.request("POST", "/mcp", frame(2, "lookup"), headers)
                r = c.getresponse()
                if mode == "sse":
                    self.assertEqual(r.readline(), b": first\n")
                    s.ready.set()
                body = r.read()
                self.assertNotIn(b"tenant-restricted", body)
                self.assertIn(b"withheld", body)
                self.assertFalse(s.delayed)
                self.assertEqual(s.seen, headers["Authorization"])
                s.value = "A"
                c.request("POST", "/mcp", frame(3, "lookup"), headers)
                self.assertIn(b'"tenant": "A"', c.getresponse().read())
        self.assertNotIn(marker, self.journal + self.stderr)
        self.assertEqual(self.rc, 0)
        self.assertEqual(self.tr["integrity"], "pass")
        self.assertEqual(
            [e["rpc"]["_meta"]["inspector/guard"]["action"] for e in self.tr["calls"]],
            ["blocked", "withheld", "forwarded"],
        )

    def test_json(self):
        self.check("json")

    def test_fragmented_sse(self):
        self.check("sse")

    def test_incomplete_sse_never_reaches_client(self):
        with self.active("partial") as (s, port, _):
            s.ready.set()
            with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=8)) as c:
                c.request("POST", "/mcp", frame(1, "lookup"))
                self.assertNotIn(b"tenant-restricted", c.getresponse().read())
        self.assertEqual(self.tr["integrity"], "unknown")
        self.assertNotEqual(self.rc, 0)

    def test_reflected_header_not_recorded(self):
        marker = secrets.token_hex(19)
        with self.active("json") as (s, port, _):
            s.value = marker
            with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=8)) as c:
                c.request("POST", "/mcp", frame(1, "lookup"), {"X-API-Key": marker})
                self.assertNotIn(marker.encode(), c.getresponse().read())
        self.assertNotIn(marker, self.journal + self.stderr)
        self.assertNotEqual(self.rc, 0)
