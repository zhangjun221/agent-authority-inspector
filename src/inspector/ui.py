"""Local single-operator console. No file browser, upload or remote execution routes."""

import json
import secrets
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .ui_handover import loads
from .ui_workspace import Console


class Server(ThreadingHTTPServer):
    def __init__(self, console, port):
        self.console = console
        self.nonce = secrets.token_hex(24)
        self.files = {}
        self.live = not hasattr(console, "reports")
        if self.live:
            files = (("live.html", "text/html"), ("live.js", "text/javascript"),
                     ("live.css", "text/css"), ("style.css", "text/css"))
        else:
            files = (("index.html", "text/html"), ("app.js", "text/javascript"),
                          ("handover.js", "text/javascript"),
                          ("style.css", "text/css"))
        for name, fmt in files:
            self.files["/" if name.endswith(".html") else "/" + name] = (
                fmt, (Path(__file__).parent / "web" / name).read_bytes()
            )
        super().__init__(("127.0.0.1", port), Handler)
        self.host = f"127.0.0.1:{self.server_port}"

    def get_request(self):
        sock, addr = super().get_request()
        sock.settimeout(6)
        return sock, addr


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # Requests may include sensitive URL fragments or arguments.

    def reply(self, data, code=200, fmt="application/json"):
        if not isinstance(data, bytes):
            data = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
        self.send_response(code)
        self.send_header("Content-Type", fmt + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy", "default-src 'self'; object-src 'none'; "
                         "base-uri 'none'; frame-ancestors 'none'; form-action 'none'; img-src 'self' data:")
        self.end_headers()
        self.wfile.write(data)

    def trusted(self, write=False):
        host = self.server.host
        origin = self.headers.get_all("Origin", [])
        return (self.headers.get_all("Host") == [host]
                and (not origin and not write or origin == ["http://" + host])
                and self.headers.get("Sec-Fetch-Site", "none") in ("none", "same-origin"))

    def do_GET(self):
        if not self.trusted():
            return self.reply({}, 403)
        path = self.path.partition("?")[0]
        if path in self.server.files:
            fmt, content = self.server.files[path]
            return self.reply(content, fmt=fmt)
        if path != "/api/state" or self.headers.get("X-Inspector-UI") != "local":
            return self.reply({}, 404)
        console = self.server.console
        try:
            with console.lock:
                data = console.state()
                if not self.server.live and self.headers.get("X-Report") != console.reports[console.variant]["digest"]:
                    data["report"] = console.reports[console.variant]
                data["nonce"] = self.server.nonce
            self.reply(data)
        except (sqlite3.Error, ValueError, OSError):
            self.reply({"error": "无法读取授权库，处置暂停"}, 503)

    def do_POST(self):
        if self.path != "/api/action" or not self.trusted(True) or (
            self.headers.get_all("X-Inspector-UI") != [self.server.nonce]
        ):
            return self.reply({}, 403)
        if (self.headers.get("Content-Type") != "application/json" or "Transfer-Encoding" in self.headers
                or len(self.headers.get_all("Content-Length", [])) != 1):
            return self.reply({}, 400)
        try:
            size = int(self.headers["Content-Length"])
            if not 0 < size <= 2048:
                return self.reply({}, 413)
            payload = self.rfile.read(size)
            if len(payload) != size:
                return self.reply({}, 400)
            event = self.server.console.dispatch(loads(payload))
        except (ValueError, TypeError, KeyError, IndexError, AttributeError, RecursionError,
                OverflowError, OSError, sqlite3.Error, RuntimeError):
            return self.reply({"error": "状态已变化或操作不可用，请核对最新记录"}, 409)
        self.reply(event)


def run(args):
    if not 0 <= args.port <= 65535:
        raise ValueError("本机端口无效")
    if args.authority_db or args.task or args.receipts:
        from .live import LiveConsole

        if not (args.authority_db and args.task) or args.resume or args.matrix or args.handover:
            raise ValueError("直连需要 --authority-db 和 --task，不得同时载入演练材料")
        console = LiveConsole(args.authority_db, args.task, args.operator, args.receipts)
    elif args.resume:
        if args.matrix or args.handover:
            raise ValueError("恢复工作区时沿用原接入摘要，不追加新输入")
        console = Console.resume(args.resume, operator=args.operator)
    else:
        console = Console(args.workspace, args.matrix,
                          operator=args.operator, handovers=args.handover)
    with Server(console, args.port) as server:
        title = f"实时任务 · {args.task}" if server.live else f"本地演练与审计记录 · {console.root}"
        print(f"Inspector · http://{server.host}/\n{title}\nCtrl+C 停止", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0
