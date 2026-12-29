"""Two producers; the same decoder, policies and release checks."""

import asyncio
import hashlib
import http.client
import json
import secrets
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import closing
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import inspector
from scopecheck import protocol
from scopecheck.remote import Events

ROOT = Path(__file__).resolve().parents[1]


class Collectors(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)
        self.trace = self.d / "a.jsonl"

    def test_python(self):
        err = PermissionError("not for the log")
        with inspector.record(self.trace) as rec:

            @rec.tool(name="echo")
            def f(x, /, n=4):
                return {"n": n, "x": x}

            self.assertEqual(f("yes"), dict(x="yes", n=4))

            @rec.tool
            def fail():
                raise err

            with self.assertRaises(PermissionError) as e:
                fail()
            self.assertIs(err, e.exception)

            @rec.tool
            def deny():
                return {"allowed": False}

            deny()

            @rec.tool
            def bad():
                raise ValueError("not for the log")

            with self.assertRaises(ValueError):
                bad()
            with self.assertRaises(ValueError):
                rec.wrap(f, name="echo")
        with self.assertRaises(RuntimeError):
            f(3)
        r = protocol.decode(self.trace)
        self.assertNotIn("not for the log", self.trace.read_text())
        self.assertTrue(r["catalog_complete"])
        self.assertEqual(list(r["tools"]), ["echo", "fail", "deny", "bad"])
        self.assertEqual(r["calls"][0]["args"], {"x": "yes", "n": 4})
        self.assertEqual(r["calls"][0]["result"], {"x": "yes", "n": 4})
        self.assertEqual([v["denied"] for v in r["calls"]], [False, True, True, False])
        self.assertTrue(r["calls"][-1]["error"])

    def test_async(self):
        async def exercise():
            with inspector.record(self.trace) as rec:

                @rec.tool
                async def ask(n):
                    await asyncio.sleep(0)
                    return n * 2

                self.assertEqual(await asyncio.gather(ask(2), ask(3)), [4, 6])

        asyncio.run(exercise())
        self.assertEqual(
            [(r["args"]["n"], r["result"]) for r in protocol.decode(self.trace)["calls"]], [(2, 4), (3, 6)]
        )

    def test_minimize_and_signal_gaps(self):
        marker = secrets.token_hex(14)
        with inspector.record(self.trace) as rec:

            @rec.tool
            def get(api_key):
                return object()

            get(marker)
        self.assertNotIn(marker, self.trace.read_text())
        self.assertEqual(protocol.decode(self.trace)["integrity"], "unknown")

    def test_sqlite_git_fs_and_missing_custom(self):
        repo = self.d / "repo"
        subprocess.run(["git", "init", "-q", repo], check=True)
        db = self.d / "db"
        with closing(sqlite3.connect(db)) as c:
            c.execute("create table notes(id integer primary key)")
        with inspector.record(
            self.trace,
            observe=[f"fs:{repo}", f"git:{repo}", f"sql=sqlite:{db}", f"mail=custom:{self.d / 'missing'}"],
        ) as rec:

            @rec.tool
            def add():
                with closing(sqlite3.connect(db)) as c:
                    c.execute("insert into notes values(1)")
                    c.commit()
                (repo / "one").write_text("done")

            add()
        for suffix in ("", ".git", ".sql", ".mail"):
            data = json.loads(Path(str(self.trace) + suffix + ".snapshot.json").read_text())
            self.assertEqual(data["complete"], suffix != ".mail", data["errors"])
            self.assertEqual(data["trace_sha256"], hashlib.sha256(self.trace.read_bytes()).hexdigest())
            if not data["errors"]:
                self.assertNotEqual(data["before"], data["after"])
        with self.assertRaises(ValueError):
            with inspector.record(repo / "log", observe=[f"fs:{repo}"]):
                pass
        with self.assertRaises(FileExistsError):
            with inspector.record(self.trace):
                pass

    def test_sse_split_events(self):
        events = []
        p = Events(events.append)
        for b in b': heartbeat\r\n\r\nid: 32\r\ndata: {"n":\r\ndata: 1}\r\n\r\ndata:\n\n':
            p.feed(bytes([b]))
        self.assertEqual([json.loads(x) for x in events], [{"n": 1}])

    def test_demo_python(self):
        self.example("python_tools.py")

    def test_demo_http(self):
        self.example("http_mcp.py")

    def example(self, name):
        target = self.d / "check"
        p = subprocess.run(
            [sys.executable, ROOT / "examples" / name, target], capture_output=True, text=True, timeout=60
        )
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("review: required", (target / "draft.yaml").read_text())
        for case, color in zip(
            ["auto", "fixed", "extra", "limited", "both"], ["yellow", "green", "red", "white", "red"]
        ):
            report = target / case / "review" / "report.json"
            r = json.loads(report.read_text())["rows"][0]
            self.assertEqual(r["color"], color)
            self.assertEqual(
                [r["cells"][k]["color"] for k in ("oo", "on", "no", "nn")], ["green", "red", "red", color]
            )
            self.assertEqual(protocol.decode(target / case / "session.jsonl")["integrity"], "pass")
            if case == "both":
                cell = r["cells"]["nn"]
                self.assertEqual(cell["axes"]["actor"], "fail")
                self.assertEqual(cell["axes"]["evidence"], "unknown")
                self.assertIn("queue", json.dumps(cell["findings"]))
            if case == "auto":
                self.assertIn("outbox.id=1", report.read_text())


class Endpoint(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        cfg = self.server
        self.rfile.read(int(self.headers["Content-Length"]))
        cfg.received = dict(self.headers)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("MCP-Session-Id", cfg.sid)
        self.send_header("Set-Cookie", "local=" + cfg.cookie)
        self.end_headers()
        self.wfile.write(b": first\n\n")
        self.wfile.flush()
        if not cfg.ready.wait(timeout=4):
            cfg.buffered = True
        self.wfile.write(cfg.event)

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.write(
            b'data: {"jsonrpc":"2.0","method":"notifications/progress","params":{"progressToken":1,"progress":1}}\n\n'
        )

    def do_DELETE(self):
        self.send_response(204)
        self.end_headers()


class HTTP(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.trace = Path(tmp.name) / "run.jsonl"

    def test_restricted_bind(self):
        p = subprocess.run(
            [
                "scopecheck",
                "record-http",
                "--listen",
                "0.0.0.0:6789",
                "--upstream",
                "http://127.0.0.1:9090",
                "--out",
                self.trace,
            ],
            capture_output=True,
        )
        self.assertEqual(p.returncode, 3)
        self.assertFalse(self.trace.exists())

    def test_headers_and_stream(self):
        self.check("ok")

    def test_echo_is_not_logged(self):
        self.check("echo")

    def test_unfinished_stream(self):
        self.check("partial")

    def check(self, mode):
        markers = [secrets.token_hex(18) for _ in range(5)]
        auth, cookie, key, sid, reply = markers
        headers = {
            "Authorization": "Bearer " + auth,
            "Cookie": SimpleCookie({"role": cookie}).output(header="").strip(),
            "X-API-Key": key,
            "MCP-Protocol-Version": "2025-11-25",
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            "MCP-Session-Id": sid,
        }
        with ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as server:
            server.sid, server.cookie = sid, reply
            server.ready, server.buffered = threading.Event(), False
            data = dict(
                jsonrpc="2.0",
                id=1,
                result=dict(structuredContent={"message": markers if mode == "echo" else "ok"}),
            )
            server.event = b"data: " + json.dumps(data).encode() + (b"\n\n" if mode != "partial" else b"")
            thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
            thread.start()
            self.addCleanup(server.shutdown)
            cmd = [
                "scopecheck",
                "record-http",
                "--listen",
                "127.0.0.1:0",
                "--upstream",
                f"http://127.0.0.1:{server.server_port}/rpc",
                "--out",
                self.trace,
            ]
            with subprocess.Popen(cmd, stderr=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
                try:
                    port = urlsplit(proc.stderr.readline().decode()).port
                    self.assertTrue(port)

                    def request(method, body=None, h=headers):
                        c = http.client.HTTPConnection("127.0.0.1", port, timeout=6)
                        self.addCleanup(c.close)
                        c.request(method, "/mcp", body, h)
                        return c.getresponse()

                    forbidden = request("GET", h={"Origin": "https://outside.invalid"})
                    self.assertEqual(forbidden.status, 403)
                    forbidden.read()
                    msg = json.dumps(
                        dict(
                            jsonrpc="2.0", id=1, method="tools/call", params={"name": "ok", "arguments": {}}
                        )
                    )
                    r = request("POST", body=iter([msg[:10].encode(), msg[10:].encode()]))
                    self.assertEqual(r.readline(), b": first\n")
                    server.ready.set()
                    self.assertEqual(r.read(), b"\n" + server.event)
                    self.assertFalse(server.buffered)
                    self.assertEqual(r.headers["MCP-Session-Id"], sid)
                    self.assertEqual(r.headers["Set-Cookie"], "local=" + reply)
                    for k, v in headers.items():
                        self.assertEqual(server.received[k], v)
                    self.assertIn(b"notifications/progress", request("GET").read())
                    self.assertEqual(request("DELETE").status, 204)
                finally:
                    proc.send_signal(signal.SIGTERM)
                    out, err = proc.communicate(timeout=10)
            self.assertEqual(proc.returncode, 0 if mode == "ok" else 2, err)
        raw = self.trace.read_bytes() + out + err
        for needle in ["Authorization", "X-API-Key", "Cookie", *markers]:
            self.assertNotIn(needle.encode(), raw)
        tr = protocol.decode(self.trace)
        self.assertEqual(tr["integrity"], "pass" if mode == "ok" else "unknown")
        if mode == "ok":
            self.assertEqual(tr["calls"][0]["result"], {"message": "ok"})
