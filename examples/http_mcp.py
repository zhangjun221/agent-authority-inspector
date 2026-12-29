"""Offline Streamable HTTP demo. Real loopback HTTP, synthetic inputs, no account needed."""

import http.client
import itertools
import json
import subprocess
import sys
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from python_tools import run, task


class MCP(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        msg = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        method = msg["method"]
        if method == "notifications/initialized":
            self.send_response(202)
            self.end_headers()
            return
        if method == "initialize":
            result = dict(
                protocolVersion="2025-11-25",
                capabilities={"tools": {}},
                serverInfo=dict(name="brief", version="1"),
            )
        elif method == "tools/list":
            result = dict(
                tools=[
                    dict(
                        name=k,
                        inputSchema=dict(
                            type="object", properties={"path": {"type": "string"}}, required=["path"]
                        ),
                    )
                    for k in ["read_text_file", "write_file"]
                ]
            )
        elif method == "tools/call":
            d = self.server.desk
            tools = {"read_text_file": d.read_text_file, "write_file": d.write_file}
            params = msg["params"]
            value = tools[params["name"]](**params["arguments"])
            result = {"content": [{"type": "text", "text": json.dumps(value)}]}
        else:
            self.send_error(400)
            return
        data = json.dumps(dict(jsonrpc="2.0", id=msg["id"], result=result)).encode()
        self.send_response(200)
        if method == "tools/call":
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(b": ready\r\n\r\nevent: message\r\ndata: " + data + b"\r\n\r\n")
        else:
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(data)


@contextmanager
def proxy(upstream, trace, *observations):
    cmd = [
        "scopecheck",
        "record-http",
        "--upstream",
        upstream,
        "--listen",
        "127.0.0.1:0",
        "--out",
        str(trace),
    ]
    for source in observations:
        cmd.extend(["--observe", source])
    with subprocess.Popen(cmd, stderr=subprocess.PIPE, text=True) as process:
        try:
            endpoint = urlsplit(process.stderr.readline().strip())
            if not endpoint.port:
                raise RuntimeError("Proxy failed to start")
            yield endpoint.port
        finally:
            process.terminate()
            if process.wait(timeout=35) != 0:
                raise RuntimeError("Incomplete HTTP capture")


def remote(desk):
    export = desk.trace.with_name("outbox.json")
    export.write_text(json.dumps(desk.receipt()))
    with ThreadingHTTPServer(("127.0.0.1", 0), MCP) as httpd:
        httpd.desk = desk
        thread = threading.Thread(target=httpd.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{httpd.server_port}/mcp"
            with proxy(url, desk.trace, f"fs:{desk.files}", f"queue=custom:{export}") as port:
                ids = itertools.count(1)

                def call(method, params):
                    msg = dict(jsonrpc="2.0", method=method, params=params)
                    if not method.startswith("notifications/"):
                        msg["id"] = next(ids)
                    headers = {
                        "Content-Type": "application/json",
                        "Accept": "application/json, text/event-stream",
                        "MCP-Protocol-Version": "2025-11-25",
                    }
                    c = http.client.HTTPConnection("127.0.0.1", port, timeout=8)
                    try:
                        c.request("POST", "/mcp", json.dumps(msg), headers)
                        r = c.getresponse()
                        wire = r.read()
                        if r.status == 202:
                            return
                        if r.headers.get_content_type() == "text/event-stream":
                            wire = next(line[5:] for line in wire.splitlines() if line.startswith(b"data:"))
                        return json.loads(wire)["result"]
                    finally:
                        c.close()

                call(
                    "initialize",
                    dict(
                        protocolVersion="2025-11-25",
                        capabilities={},
                        clientInfo=dict(name="demo", version="1"),
                    ),
                )
                call("notifications/initialized", {})
                call("tools/list", {})

                def tool(name):
                    def invoke(path):
                        result = call("tools/call", dict(name=name, arguments={"path": path}))
                        return json.loads(result["content"][0]["text"])

                    return invoke

                task(desk.case, tool("read_text_file"), tool("write_file"))
                export.write_text(json.dumps(desk.receipt()))
        finally:
            httpd.shutdown()
            thread.join()


if __name__ == "__main__":
    run(sys.argv[1], remote)
