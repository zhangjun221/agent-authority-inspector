"""One loopback endpoint per capture. Relay HTTP bodies; journal only decoded JSON-RPC."""

import http.client as client
import json
import re
import signal
import socket
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from .capture import SENSITIVE, capture
from .wire import parse

LIMIT = 8 * 1024 * 1024
HOP = {
    "connection",
    "keep-alive",
    "proxy-authorization",
    "proxy-authenticate",
    "transfer-encoding",
    "content-length",
    "upgrade",
    "trailer",
    "te",
    "host",
    "expect",
}


def forwarded(headers):
    skip = HOP | {s.strip().lower() for s in headers.get("Connection", "").split(",")}
    return [(k, v) for k, v in headers.items() if k.lower() not in skip]


def body(h):
    enc = h.headers.get("Transfer-Encoding")
    lengths = h.headers.get_all("Content-Length", [])
    if len(lengths) > 1 or (enc and (lengths or enc.lower() != "chunked")):
        raise ValueError()
    data = bytearray()
    while True:
        size = int(h.rfile.readline(128).split(b";")[0], 16) if enc else int(lengths[0]) if lengths else 0
        if not 0 <= size <= LIMIT - len(data):
            raise ValueError()
        if size == 0:
            if enc:
                client.parse_headers(h.rfile)
            return bytes(data)
        part = h.rfile.read(size)
        if len(part) != size:
            raise ValueError()
        data.extend(part)
        if not enc:
            return bytes(data)
        if h.rfile.read(2) != b"\r\n":
            raise ValueError()


def secrets(headers):
    values = set()
    for k, v in headers.items():
        if SENSITIVE.search(k) or re.search("auth|token|key", k, re.I):
            values.add(v)
            if "cookie" in k.lower():
                pairs = v.split(";") if k.lower() == "cookie" else [v.split(";", 1)[0]]
                values.update(part.partition("=")[2].strip().strip('"') for part in pairs if "=" in part)
            if "auth" in k.lower():
                values.add(v.split(" ", 1)[-1])
    return values - {""}


class Events:
    """SSE framing is independent of HTTP chunks. Comments and empty data are heartbeats."""

    def __init__(self, emit):
        self.emit = emit
        self.buf = b""
        self.data = bytearray()

    def feed(self, chunk):
        self.buf += chunk
        parts = re.split(rb"\r\n|\n|\r(?!\n|$)", self.buf)
        self.buf = parts.pop()
        for line in parts:
            if not line:
                if self.data.strip():
                    self.emit(bytes(self.data))
                self.data.clear()
            elif line.startswith(b"data:"):
                self.data.extend(line[5:].removeprefix(b" ") + b"\n")
            if len(self.data) > LIMIT:
                raise ValueError()
        if len(self.buf) > LIMIT:
            raise ValueError()


class Relay(BaseHTTPRequestHandler):
    timeout = 30
    protocol_version = "HTTP/1.1"  # Close framing avoids buffering the stream.

    def log_message(self, *args):
        pass

    def do_POST(self):
        self.connection.settimeout(30)
        server = self.server
        log = server.log
        host, port = server.server_address
        allowed = {f"{host}:{port}", f"localhost:{port}"}
        if (
            len(self.headers.get_all("Host", [])) != 1
            or self.headers.get("Host") not in allowed
            or any(
                origin not in {"http://" + h for h in allowed}
                for origin in self.headers.get_all("Origin", [])
            )
        ):
            self.send_error(403)
            return
        if self.path not in ("/", "/mcp", server.url.path or "/"):
            self.send_error(404)
            return
        server.remember(self.headers)

        def emit(raw, side="out"):
            msg = parse(raw)
            if not msg:
                log.failed = True
                return
            # No HTTP headers in the journal. Drop reflected credentials even inside an RPC body.
            text = json.dumps(msg, ensure_ascii=False, separators=(",", ":"))
            if any(value in text for value in server.private):
                log.failed = True
                return
            log.feed(side, (json.dumps(msg, ensure_ascii=True, separators=(",", ":")) + "\n").encode())

        url = server.url
        conn = (client.HTTPSConnection if url.scheme == "https" else client.HTTPConnection)(
            url.hostname, url.port, timeout=30
        )
        sent = False
        upstream = None
        try:
            raw = body(self)
            if self.command == "POST":
                emit(raw, "in")
            headers = {k: v for k, v in forwarded(self.headers) if k.lower() != "accept-encoding"}
            headers["Accept-Encoding"] = "identity"
            conn.connect()
            upstream = conn.sock
            server.active.add(upstream)
            conn.request(self.command, url.path or "/", body=raw or None, headers=headers)
            with conn.getresponse() as response:
                server.remember(response.headers)
                self.send_response_only(response.status)
                for k, v in forwarded(response.headers):
                    self.send_header(k, v)
                self.send_header("Connection", "close")
                self.end_headers()
                sent = True
                kind = response.headers.get_content_type()
                events = Events(emit) if kind == "text/event-stream" else None
                data = bytearray()
                if response.status >= 400 and self.command == "POST":
                    log.failed = True
                while chunk := response.read1(32768):
                    if events:
                        events.feed(chunk)
                    elif self.command == "POST" and len(data) <= LIMIT:
                        data.extend(chunk)
                    self.wfile.write(chunk)
                    self.wfile.flush()
                if response.length or (events and (events.data or events.buf.strip())):
                    log.failed = True
                if data:
                    if kind == "application/json" and len(data) <= LIMIT:
                        emit(bytes(data))
                    else:
                        log.failed = True
        except (OSError, ValueError, client.HTTPException):
            log.failed = True
            if not sent:
                self.send_error(502)
        finally:
            server.active.discard(upstream)
            conn.close()

    do_GET = do_DELETE = do_POST


class Local(ThreadingHTTPServer):
    daemon_threads = False

    def remember(self, headers):
        # Protect echoed values across requests in the same session.
        with self.state_lock:
            self.private = self.private.union(
                json.dumps(v, ensure_ascii=False)[1:-1] for v in secrets(headers)
            )
            session = headers.get("MCP-Session-Id")
            if session and self.session and self.session != session:
                self.log.failed = True
            if session:
                self.session = session

    def handle_error(self, *args):
        self.log.failed = True


def run(args):
    host, _, port = args.listen.rpartition(":")
    url = urlsplit(args.upstream)
    if (
        host != "127.0.0.1"
        or not port.isdigit()
        or not 0 <= int(port) <= 65535
        or url.scheme not in ("http", "https")
        or not url.hostname
        or url.username is not None
        or url.query
        or url.fragment
        or url.port == 0
        or (url.scheme == "http" and url.hostname not in ("localhost", "127.0.0.1", "::1"))
    ):
        raise ValueError(
            "Use 127.0.0.1:PORT and HTTPS (HTTP only on loopback), without credentials or query"
        )
    stop = threading.Event()
    with capture(args.out, args.observe, "http") as log:
        with Local((host, int(port)), Relay) as server:
            server.log, server.url, server.timeout = log, url, 0.2
            server.state_lock = threading.Lock()
            server.active, server.private, server.session = set(), frozenset(), None
            saved = {
                sig: signal.signal(sig, lambda *_: stop.set()) for sig in (signal.SIGINT, signal.SIGTERM)
            }
            try:
                print(f"http://127.0.0.1:{server.server_port}/mcp", file=sys.stderr, flush=True)
                while not stop.is_set():
                    server.handle_request()
            finally:
                for sock in server.active.copy():
                    try:
                        sock.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                for sig, handler in saved.items():
                    signal.signal(sig, handler)
    return 2 if log.failed else 0
