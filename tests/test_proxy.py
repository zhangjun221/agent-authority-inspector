"""Black-box stdio parity and fault probes. No model or customer data."""

import base64
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
from scopecheck import protocol


def read(path):
    tr = protocol.decode(path)
    return tr["calls"], [(g["line"], g["reason"]) for g in tr["gaps"]], tr["tools"]


def frames(path):
    return [json.loads(x) for x in path.read_text().splitlines()]


def data(path, side):
    return b"".join(
        x["wire"].encode() if "wire" in x else base64.b64decode(x["base64"])
        for x in frames(path)
        if x.get("direction") == side
    )


def rpc(**obj):
    return json.dumps(dict(jsonrpc="2.0", **obj), ensure_ascii=False).encode() + b"\n"


class Relay(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.path = self.folder / "log.jsonl"
        self.prefix = [sys.executable, "-m", "scopecheck", "record", "--out", self.path, "--"]

    def invoke(self, program, body=b"", args=()):
        cmd = [sys.executable, "-I", "-S", "-c", program, *args]
        vanilla, wrapped = [
            subprocess.run(pre + cmd, input=body, capture_output=True, timeout=12)
            for pre in ([], self.prefix)
        ]
        self.assertEqual(
            (vanilla.returncode, vanilla.stdout, vanilla.stderr),
            (wrapped.returncode, wrapped.stdout, wrapped.stderr),
        )
        self.assertEqual(data(self.path, "in"), body)
        self.assertEqual(data(self.path, "out"), vanilla.stdout)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        f = frames(self.path)
        self.assertEqual(f[-1]["type"], "end")
        self.assertEqual([r["n"] for r in f], list(range(1, len(f) + 1)))
        self.assertTrue(all(r["time_ns"] > 0 for r in f))

    def test_crlf_utf8_partial_binary_blank_and_stderr(self):
        self.invoke(
            "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read()); print('warn',file=sys.stderr)",
            b"\r\n" + rpc(id=1, method="中 文").replace(b"\n", b"\r\n") + b"\x00\xff\nnot-json",
        )
        self.assertTrue(read(self.path)[1])

    def test_backpressure_both_directions(self):
        self.invoke(
            "import sys; sys.stdout.buffer.write(b'z'*1800000+b'\\n');sys.stdout.buffer.flush();sys.stdout.buffer.write(sys.stdin.buffer.read())",
            rpc(method="notification", params={"v": "x" * 1400000}),
        )

    def test_response_before_newline_and_fragmented_request(self):
        cmd = self.prefix + [
            sys.executable,
            "-u",
            "-c",
            "import sys; a=sys.stdin.buffer.read(2);sys.stdout.buffer.write(a);sys.stdout.flush();sys.stdout.buffer.write(sys.stdin.buffer.read())",
        ]
        with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as p:
            import select

            p.stdin.write(b'{"')
            p.stdin.flush()
            self.assertTrue(select.select([p.stdout], [], [], 5)[0])
            self.assertEqual(p.stdout.read(2), b'{"')
            rest = b'jsonrpc":"2.0","method":"ping"}\n'
            self.assertEqual(p.communicate(rest, timeout=5)[0], rest)
        self.assertEqual(data(self.path, "in"), data(self.path, "out"))

    def test_interleaved_typed_ids_error_and_notify(self):
        body = b"".join(
            rpc(id=i, method="tools/call", params=dict(name=n, arguments={"x": i}))
            for i, n in [(7, "read"), ("7", "commit")]
        ) + rpc(method="notifications/cancelled", params={"requestId": 7})
        reply = (
            rpc(id="7", result={"structuredContent": {"ok": True}})
            + rpc(method="notifications/progress")
            + rpc(id=7, error={"code": -1, "message": "denied"})
        )
        self.invoke("import sys; sys.stdin.buffer.read();sys.stdout.buffer.write(" + repr(reply) + ")", body)
        calls, gaps, _ = read(self.path)
        self.assertFalse(gaps)
        self.assertEqual([(r["name"], r["error"]) for r in calls], [("commit", False), ("read", True)])
        self.assertEqual(calls[0]["result"], {"ok": True})

    def test_server_initiated_same_id_and_reuse(self):
        req = rpc(id=0, method="ping")
        ack = rpc(id=0, result={})
        cmd = (
            "import sys;f=sys.stdin.buffer;o=sys.stdout.buffer;f.readline();o.write("
            + repr(req)
            + ");o.flush();f.readline();o.write("
            + repr(ack)
            + ");o.flush();f.readline();o.write("
            + repr(ack)
            + ")"
        )
        with subprocess.Popen(
            self.prefix + [sys.executable, "-c", cmd], stdin=subprocess.PIPE, stdout=subprocess.PIPE
        ) as p:
            for send, want in [(req, req), (ack, ack), (req, ack)]:
                p.stdin.write(send)
                p.stdin.flush()
                self.assertEqual(p.stdout.readline(), want)
            p.communicate(timeout=5)
        self.assertEqual(read(self.path)[1], [])

    def test_nonzero_exit_and_literal_argv(self):
        self.invoke("import sys;print(sys.argv[1]);sys.exit(17)", args=["--x=two words; echo ignored"])
        self.assertEqual(frames(self.path)[-1]["rc"], 17)

    def test_does_not_wait_on_open_client_when_server_exits(self):
        with subprocess.Popen(
            self.prefix + ["/usr/bin/true"], stdin=subprocess.PIPE, stdout=subprocess.PIPE
        ) as p:
            self.assertEqual(p.wait(timeout=5), 0)

    def test_signal_forwarding(self):
        child = "import signal,time,sys;signal.signal(signal.SIGTERM,lambda *a:sys.exit(24));print('ready',flush=True);time.sleep(10)"
        with subprocess.Popen(
            self.prefix + [sys.executable, "-c", child], stdin=subprocess.PIPE, stdout=subprocess.PIPE
        ) as p:
            self.assertEqual(p.stdout.readline(), b"ready\n")
            p.terminate()
            self.assertEqual(p.wait(timeout=5), 24)
        self.assertEqual(frames(self.path)[-1]["rc"], 24)

    def test_no_overwrite_and_bad_command(self):
        a = subprocess.run(self.prefix + ["/missing/mcp-no-such-command"], capture_output=True)
        self.assertNotEqual(a.returncode, 0)
        self.assertEqual(a.stdout, b"")
        original = self.path.read_bytes()
        b = subprocess.run(self.prefix + ["/bin/cat"], capture_output=True)
        self.assertNotEqual(b.returncode, 0)
        self.assertEqual(original, self.path.read_bytes())

    def test_tool_error_duplicate_and_disconnected(self):
        call = rpc(id=0, method="tools/call", params={"name": "get"})
        self.invoke(
            "import sys;sys.stdin.buffer.read();sys.stdout.buffer.write("
            + repr(rpc(id=0, result={"isError": True, "content": []}))
            + ")",
            call + rpc(id=2, method="ping") * 2 + rpc(id=3, method="ping"),
        )
        calls, gaps, _ = read(self.path)
        self.assertTrue(calls[0]["error"])
        self.assertEqual({d[1] for d in gaps}, {"unanswered request", "overlapping request id"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
