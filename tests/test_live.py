"""Use the installed core only. No framework packages or live provider required."""
import asyncio
import http.client
import json
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from inspector import Authority, Receipt, Session, guard
from inspector.live import LiveConsole, Monitor, publish_receipt
from inspector.ui import Server


class LiveTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = self.root/"auth.db"
        self.rc = self.root/"receipts.db"
        self.policy = dict(allow=["write"], rules=[dict(tool="write", max=1)])
        self.auth = Authority.issue(self.db, "test", self.policy)

    def connect(self):
        return LiveConsole(self.db, "test", "reviewer", self.rc)

    def prepare(self):
        with guard(self.root/"task.jsonl", contract=self.policy, authority=self.auth) as tools:
            session = Session(tools, obligations=["write"])
            monitor = Monitor(session, "test")
            async def submit(args):
                return {"accepted": True}
            with self.assertRaises(PermissionError):
                asyncio.run(tools.invoke(session, "write", {"v": "private payload"}, submit))
            monitor.emit("end")
        self.console = self.connect()
        self.hold, = self.auth.holds()
        self.assertEqual(self.hold.state, "pending")

    def act(self, action):
        return self.console.dispatch(dict(target="test", action=action,
            ticket="" if action in ("takeover", "revoked") else self.hold.ticket,
            revision=self.console.state()["revision"]))["result"]

    def receipt(self, outcome):
        publish_receipt(self.rc, self.hold, Receipt(self.hold.ticket, outcome, "receipt-1", True, True))

    def test_stop_and_reopen(self):
        self.prepare()
        self.assertNotIn("private payload", json.dumps(self.console.state()))
        self.assertEqual(self.act("takeover"), "takeover")
        self.assertEqual(self.act("inspect"), "pending")
        self.receipt("applied")
        self.assertEqual(self.act("inspect"), "verified")
        self.console = self.connect()
        self.assertEqual(self.act("close"), "consumed")
        self.assertEqual(self.console.state()["status"], "takeover")
        with self.assertRaises(ValueError):
            self.act("close")

    def test_no_release_after_revocation(self):
        self.prepare()
        self.act("revoked")
        self.receipt("not_applied")
        self.assertEqual(self.act("close"), "pending")
        self.assertEqual(self.act("inspect"), "verified")
        self.assertEqual(self.act("close"), "closed_unapplied")
        self.assertEqual(self.console.state()["status"], "revoked")
        self.assertEqual(list(self.console.state()["used"].values()), [1])

    def test_close_rechecks_receiver(self):
        self.prepare()
        self.act("takeover")
        self.receipt("not_applied")
        self.act("inspect")
        self.receipt("applied")
        self.assertEqual(self.act("close"), "pending")
        self.assertEqual(self.auth.holds()[0].state, "pending")

    def test_mismatch_or_stale(self):
        self.prepare()
        self.act("takeover")
        self.receipt("applied")
        with closing(sqlite3.connect(self.rc)) as db, db:
            db.execute("UPDATE inspector_receipts SET operation='other'")
        self.assertEqual(self.act("inspect"), "pending")
        for task, rev in (("other", self.console.state()["revision"]), ("test", 0)):
            with self.assertRaises(ValueError):
                self.console.dispatch(dict(target=task, ticket=self.hold.ticket, action="inspect", revision=rev))
        with self.assertRaises(ValueError):
            LiveConsole(self.db, "other", "reviewer")

    def test_ui_does_not_accept_supplied_outcome(self):
        self.prepare()
        with self.assertRaises(ValueError):
            self.console.dispatch(dict(target="test", ticket=self.hold.ticket, action="close",
                                      revision=1, outcome="applied"))
        self.assertEqual(self.auth.holds()[0].state, "pending")

    def command(self, transport):
        policy = self.root/"policy.yaml"
        policy.write_text(json.dumps(self.policy))
        return ["scopecheck", transport, "--out", str(self.root/"mcp.jsonl"), "--live",
                "--guard", str(policy), "--task", "test", "--authority-db", str(self.db)]

    @staticmethod
    def call(i):
        return json.dumps(dict(id=i, jsonrpc="2.0", method="tools/call",
                               params=dict(name="write", arguments={"v":"x"}))).encode()

    def stop_from_ui(self):
        console = self.connect()
        with Server(console, 0) as ui:
            thread = threading.Thread(target=ui.serve_forever, kwargs={"poll_interval": .02}, daemon=True)
            thread.start()
            try:
                with closing(http.client.HTTPConnection(ui.host, timeout=5)) as c:
                    c.request("GET", "/api/state", headers={"X-Inspector-UI":"local"})
                    result = json.loads(c.getresponse().read())
                    c.request("POST", "/api/action",
                        json.dumps(dict(action="takeover",target="test",ticket="",revision=result["revision"])),
                        {"X-Inspector-UI":result["nonce"],"Content-Type":"application/json",
                         "Origin":"http://" + ui.host})
                    self.assertEqual(json.loads(c.getresponse().read())["result"], "takeover")
            finally:
                ui.shutdown()
                thread.join()

    def test_stdio_live(self):
        script = """import sys,json
for row in sys.stdin:
 print(json.dumps(dict(jsonrpc="2.0",id=json.loads(row)["id"],result=dict(structuredContent={"committed":True}))),flush=True)
"""
        with subprocess.Popen(self.command("record")+["--", sys.executable, "-c", script],
                              stdin=subprocess.PIPE,stdout=subprocess.PIPE) as p:
            try:
                for i in (1, 2):
                    p.stdin.write(self.call(i)+b"\n")
                    p.stdin.flush()
                    row=json.loads(p.stdout.readline())
                    if i == 1:
                        self.assertTrue(row["result"]["structuredContent"]["committed"])
                        self.stop_from_ui()
                    else:
                        self.assertTrue(row["result"]["isError"])
            finally:
                p.stdin.close()
                p.wait(timeout=10)
        self.assertEqual(self.connect().state()["status"],"takeover")

    def test_http_live(self):
        received = []
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                data=json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                received.append(data["id"])
                result=json.dumps(dict(jsonrpc="2.0",id=data["id"],
                                       result=dict(structuredContent={"committed":True}))).encode()
                self.send_response(200)
                self.send_header("Content-Type","application/json")
                self.send_header("Content-Length",str(len(result)))
                self.end_headers()
                self.wfile.write(result)
            def log_message(self,*args):
                pass
        with ThreadingHTTPServer(("127.0.0.1",0),Handler) as upstream:
            thread=threading.Thread(target=upstream.serve_forever,daemon=True)
            thread.start()
            cmd=self.command("record-http")+["--listen","127.0.0.1:0",
                 "--upstream",f"http://127.0.0.1:{upstream.server_port}/mcp"]
            with subprocess.Popen(cmd,stderr=subprocess.PIPE,text=True) as p:
                try:
                    url=urlsplit(p.stderr.readline().strip())
                    for i in (1,2):
                        with closing(http.client.HTTPConnection("127.0.0.1",url.port,timeout=5)) as c:
                            c.request("POST",url.path or "/",self.call(i),{"Content-Type":"application/json"})
                            row=json.loads(c.getresponse().read())
                            if i == 1:
                                self.assertTrue(row["result"]["structuredContent"]["committed"])
                                self.stop_from_ui()
                            else:
                                self.assertTrue(row["result"]["isError"])
                finally:
                    p.terminate()
                    p.wait(timeout=8)
                    upstream.shutdown()
                    thread.join()
            self.assertEqual(received,[1])
            self.assertEqual(self.connect().state()["status"],"takeover")
