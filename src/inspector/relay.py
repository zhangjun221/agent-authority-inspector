"""Transport-neutral MCP mediation for one client session. Never executes a tool itself."""

from contextlib import contextmanager

from scopecheck.capture import capture
from scopecheck.observers import encoded
from scopecheck.wire import parse

from .authority import Authority
from .guard import Blocked, Gate

PASS = {"initialize", "ping", "tools/list", "resources/list", "resources/templates/list", "prompts/list"}
CALL = {"tools/call", "resources/read"}
LIMIT = 8 * 1024 * 1024


def failure(uid, code, message):
    return encoded(dict(jsonrpc="2.0", id=uid, error=dict(code=code, message=message)))


def refusal(uid, reason, resource=False, *, sent=False):
    status = "withheld" if sent else "blocked"
    text = (
        "Guard withheld · 已转发，执行结果待核，勿自动重试"
        if sent
        else "Guard " + reason + " · 未转发本次请求"
    )
    if resource:
        return failure(uid, -32003, text)
    return encoded(
        dict(
            jsonrpc="2.0",
            id=uid,
            result=dict(
                isError=True,
                content=[dict(type="text", text=text)],
                structuredContent=dict(denied=True, decision=reason, action=status, forwarded=sent),
            ),
        )
    )


class Bridge:
    def __init__(self, gate, log):
        self.log, self.gate = log, gate
        self.pending = {}
        self.streams = {"in": bytearray(), "out": bytearray()}

    def record(self, direction, msg):
        self.log.feed(direction, encoded(msg) + b"\n")

    def bad(self, uid=None):
        self.log.failed = True
        return failure(uid, -32600, "Guard rejected invalid or unbound frame")

    def request(self, raw):
        """None forwards the original frame. A byte string answers locally instead."""
        msg = parse(raw)
        if not msg:
            return self.bad()
        uid = msg.get("id")
        method = msg.get("method")
        if "id" in msg and type(uid) not in (int, str):
            return self.bad()
        with self.gate.lock:
            if "method" not in msg:
                if "id" not in msg or ("result" in msg) == ("error" in msg):
                    return self.bad()
                self.record("in", msg)  # reply to a server request
                return None
            if not isinstance(method, str) or "error" in msg or "result" in msg:
                return self.bad(uid)
            if uid is None:
                if not method.startswith("notifications/"):
                    return self.bad()
                self.record("in", msg)
                return None
            if uid in self.pending:
                return self.bad(uid)
            if method in PASS:
                self.pending[uid] = None
                self.record("in", msg)
                return None
            if method not in CALL:
                self.log.failed = True
                return failure(uid, -32601, "Method outside Guard scope")
            p = msg.get("params")
            if not isinstance(p, dict) or "task" in p:
                return self.bad(uid)
            if method == "tools/call":
                name, args = p.get("name"), p.get("arguments", {})
                if (
                    not isinstance(name, str)
                    or not name
                    or name == "resources/read"
                    or not isinstance(args, dict)
                ):
                    return self.bad(uid)
            else:
                if not isinstance(p.get("uri"), str):
                    return self.bad(uid)
                name, args = method, {"uri": p["uri"]}
            self.record("in", msg)
            call = self.gate.start(name, args, self.log.seq, self.log.last_ns, False)
            try:
                self.gate.proxy_check(call, "dispatch", self.log.failed)
            except Blocked as exc:
                self._finish(
                    uid, call, dict(isError=True, structuredContent=dict(denied=True, decision=exc.decision))
                )
                return refusal(uid, exc.decision, method == "resources/read")
            self.pending[uid] = call
            self.gate.pending.add((name, call["event"]["request"]))
            return None

    def _finish(self, uid, call, result):
        # Guard metadata belongs only to the local journal, never to the MCP client.
        self.gate.finish(call, result, self.log.seq + 1)
        self.record("out", dict(jsonrpc="2.0", id=uid, result=result))

    def response(self, raw, *, expected=...):
        """Withhold a disallowed result before any of its payload reaches the client."""
        msg = parse(raw)
        if not msg:
            return self.bad()
        uid = msg.get("id")
        with self.gate.lock:
            if "method" in msg:
                if "result" in msg or "error" in msg:
                    return self.bad()
                self.record("out", msg)
                return raw
            if (
                type(uid) not in (int, str)
                or uid not in self.pending
                or (expected is not ... and uid != expected)
                or ("result" in msg) == ("error" in msg)
            ):
                return self.bad()
            call = self.pending.pop(uid)
            if call is None:
                self.record("out", msg)
                return raw
            result = msg.get("result")
            if "error" in msg:
                result = dict(isError=True, structuredContent=dict(error="rpc_error"))
            if not isinstance(result, dict):
                return self.bad(uid)
            result = {k: v for k, v in result.items() if k != "_meta"}
            resource = call["event"]["name"] == "resources/read"
            if resource and "contents" in result:
                result["structuredContent"] = result["contents"]
            try:
                self.gate.inspect(call, result, self.log.failed)
                if result.get("isError") and self.gate.mode == "enforce":
                    # RPC/transport failures do not authorize the release of unreviewed error data.
                    call["note"].update(decision="unknown", action="withheld", reasons=["upstream_error"])
                    return refusal(uid, "unknown", resource, sent=True)
            except Blocked as exc:
                return refusal(uid, exc.decision, resource, sent=True)
            finally:
                self._finish(uid, call, result)
            return raw

    def chunk(self, side, data, send, reply):
        buf = self.streams[side]
        buf.extend(data)
        while (i := buf.find(b"\n")) >= 0:
            frame = bytes(buf[: i + 1])
            del buf[: i + 1]
            if len(frame) > LIMIT:
                raise ValueError("MCP frame exceeds limit")
            if side == "in":
                denied = self.request(frame)
                if denied is not None:
                    reply(denied + b"\n")
                else:
                    send(frame)
            else:
                checked = self.response(frame)
                reply(checked if checked.endswith(b"\n") else checked + b"\n")
        if len(buf) > LIMIT:
            raise ValueError("MCP frame exceeds limit")


@contextmanager
def session(args, transport):
    authority = Authority(args.authority_db, args.task) if args.authority_db else None
    gate = Gate(args.guard, "shadow" if args.shadow else "enforce", authority)
    with capture(args.out, args.observe, transport + "-guard") as log:
        bridge = Bridge(gate, log)
        try:
            yield bridge
        finally:
            if bridge.pending or gate.pending or any(bridge.streams.values()):
                log.failed = True
