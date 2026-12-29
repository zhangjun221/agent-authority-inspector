"""Newline-delimited MCP stdio relay. Analysis is never used to reconstruct forwarded bytes."""

import base64
import datetime
import hashlib
import json
import os
import signal
import subprocess
import sys
import threading
import time


def unique(pairs):
    result = {}
    for k, v in pairs:
        if k in result:
            raise ValueError("duplicate key")
        result[k] = v
    return result


def parse(raw):
    try:
        msg = json.loads(
            raw.decode("utf8"),
            object_pairs_hook=unique,
            parse_constant=lambda x: (_ for _ in ()).throw(ValueError()),
        )
        if isinstance(msg, dict) and msg.get("jsonrpc") == "2.0":
            return msg
    except (ValueError, UnicodeError, RecursionError):
        pass
    return None


def writeall(fd, data):
    view = memoryview(data)
    while view:
        n = os.write(fd, view)
        if not n:
            raise BrokenPipeError
        view = view[n:]


class Recorder:
    def __init__(self, path, *, source=None):
        self.f = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        self.lock = threading.Lock()
        self.buffers = {"in": bytearray(), "out": bytearray()}
        self.lines = {"in": 0, "out": 0}
        self.seq, self.failed = 0, False
        self.digest = hashlib.sha256()
        self.log(type="start", schema="scopecheck.mcp/1", **({"source": source} if source else {}))

    def log(self, **record):
        self.seq += 1
        self.last_ns = time.time_ns()
        entry = {"n": self.seq, "time_ns": self.last_ns, **record}
        try:
            data = (json.dumps(entry, ensure_ascii=True, separators=(",", ":")) + "\n").encode()
            writeall(self.f, data)
            self.digest.update(data)
        except OSError:
            if not self.failed:
                print("ScopeCheck 录包写入失败，继续透传。", file=sys.stderr)
            self.failed = True

    def line(self, direction, raw):
        self.lines[direction] += 1
        try:
            encoded = {"wire": raw.decode("utf8")}
        except UnicodeError:
            encoded = {"base64": base64.b64encode(raw).decode("ascii")}
        msg = parse(raw)
        kind = "invalid"
        if msg:
            kind = msg.get("method") or ("error" if "error" in msg else "response")
            if not isinstance(kind, str):
                kind = "invalid"
        self.log(type="frame", direction=direction, line=self.lines[direction], kind=kind, **encoded)

    def feed(self, direction, data):
        with self.lock:
            buf = self.buffers[direction]
            start = 0
            while True:
                end = data.find(b"\n", start)
                if end == -1:
                    buf.extend(data[start:])
                    break
                buf.extend(data[start : end + 1])
                self.line(direction, bytes(buf))
                buf.clear()
                start = end + 1

    def finish(self, code):
        with self.lock:
            for side, buf in self.buffers.items():
                if buf:
                    self.line(side, bytes(buf))
                    buf.clear()
            self.log(type="end", rc=code, lines=self.lines, sha256=self.digest.hexdigest())
            os.close(self.f)


def record(command, out=None, eof_on_term=False):
    if not command:
        raise ValueError("请在 -- 后提供 MCP 服务器命令")
    path = out or "scopecheck-" + datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f") + ".jsonl"
    trace = Recorder(path)
    if not out:
        print("ScopeCheck 录包 " + path, file=sys.stderr)
    return run(command, trace, eof_on_term)


def run(command, trace, eof_on_term, bridge=None):
    if not command:
        raise ValueError("请在 -- 后提供 MCP 服务器命令")
    try:
        child = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=None,
            bufsize=0,
            start_new_session=eof_on_term,
        )
    except OSError:
        if not bridge:
            trace.finish(127)
        raise
    done = threading.Event()

    def forward(sig, frame):
        if sig == signal.SIGTERM and eof_on_term and not done.is_set():
            done.set()
            child.stdin.close()

            def fallback():
                if child.poll() is None:
                    child.terminate()

            timer = threading.Timer(1.0, fallback)
            timer.daemon = True
            timer.start()
            return
        if child.poll() is None:
            child.send_signal(sig)

    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, forward)

    output_lock = threading.Lock()

    def reply(data):
        with output_lock:
            writeall(1, data)

    def send():
        try:
            while not done.is_set():
                data = os.read(0, 65536)
                if not data or done.is_set():
                    break
                if bridge:
                    bridge.chunk("in", data, lambda b: writeall(child.stdin.fileno(), b), reply)
                else:
                    trace.feed("in", data)
                    writeall(child.stdin.fileno(), data)
        except (BrokenPipeError, OSError, ValueError):
            if bridge:
                trace.failed = True
        finally:
            child.stdin.close()

    sender = threading.Thread(target=send, daemon=True)
    sender.start()
    try:
        while True:
            data = os.read(child.stdout.fileno(), 65536)
            if not data:
                break
            if bridge:
                bridge.chunk("out", data, None, reply)
            else:
                trace.feed("out", data)
                writeall(1, data)
    except (BrokenPipeError, OSError, ValueError):
        child.terminate()
    finally:
        child.stdout.close()
        code = child.wait()
        done.set()
        if not bridge:
            trace.finish(code)
        elif code or bridge.pending or any(bridge.streams.values()):
            trace.failed = True
    return 74 if trace.failed else (code if code >= 0 else 128 - code)
