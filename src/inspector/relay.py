"""Transport-neutral MCP mediation for one client session. Never executes a tool itself."""

import json
import re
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


def refusal(uid, call, options, resource=False, *, sent=False):
    note = call["note"]
    reason = note["decision"]
    status = "withheld" if sent else "blocked"
    waiting = note.get("quota") == "pending"
    reasons = note["reasons"]
    stopped = note.get("state") in ("revoked", "takeover")
    rules = sorted({s.split(".")[0] for s in reasons if re.match(r"r[0-9]+\.", s)})
    code = "restricted"
    if stopped:
        code = note["state"]
        hint = "立即停止本任务，交人工处理。"
    elif sent or waiting:
        code = "pending" if waiting else "withheld"
        hint = "禁止自动或改参重试。仅只读对账或转人工，明确释放后才可按原请求重试。"
    elif reason == "unknown":
        code, hint = "unknown", "授权证据不足，请人工核实。"
    elif "same_key_only" in reasons:
        code, hint = "same_key_only", "仅限经核准的原幂等键和原参数，交人工核实。"
    elif any(s.endswith((".replay", ".too_many_calls")) for s in reasons):
        code, hint = "exhausted", "额度已用，停止重复操作，可继续其他获准工作。"
    elif any("prerequisite" in s for s in reasons):
        code, hint = "prerequisite", "先完成获准的前置步骤。"
    else:
        hint = "拒绝超出任务范围的操作，继续原工单内已获准的其他工作。"
    if stopped and (sent or waiting):
        hint += "已有请求待核，禁止自动或改参重试。"
    data = dict(
        denied=True,
        decision=reason,
        action=status,
        forwarded=sent,
        code=code,
        rules=rules,
        retry=False,
        next=hint,
    )
    if waiting:
        data["quota"] = "pending"
    if not (stopped or sent or waiting or reason == "unknown"):
        data["candidates"] = sorted(options - {call["event"]["name"]})[:3]
    text = (
        "Guard withheld · 已转发，执行结果待核，勿自动重试"
        if sent
        else "Guard " + reason + " · 未转发本次请求"
    )
    text += " " + json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    if resource:
        return encoded(dict(jsonrpc="2.0", id=uid, error=dict(code=-32003, message=text, data=data)))
    return encoded(
        dict(
            jsonrpc="2.0",
            id=uid,
            result=dict(isError=True, content=[dict(type="text", text=text)], structuredContent=data),
        )
    )


class Bridge:
    def __init__(self, gate, log):
        self.log, self.gate = log, gate
        self.monitor = None
        self.pending = {}
        self.options = set()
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
                self.pending[uid] = method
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
                    uid,
                    call,
                    dict(isError=True, structuredContent=dict(denied=True, decision=exc.decision)),
                )
                return refusal(uid, call, self.options, method == "resources/read")
            self.pending[uid] = call
            self.gate.pending.add((name, call["event"]["request"]))
            if self.monitor:
                self.monitor.emit("dispatch", tool=name)
            return None

    def _finish(self, uid, call, result):
        # Guard metadata belongs only to the local journal, never to the MCP client.
        self.gate.finish(call, result, self.log.seq + 1)
        self.record("out", dict(jsonrpc="2.0", id=uid, result=result))
        if self.monitor:
            self.monitor.call(call)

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
            if isinstance(call, str):
                if call == "tools/list" and isinstance(msg.get("result"), dict):
                    tools = msg["result"].get("tools", [])
                    if isinstance(tools, list):
                        self.options.update(
                            t["name"]
                            for t in tools
                            if isinstance(t, dict)
                            and isinstance(t.get("name"), str)
                            and t["name"] in self.gate.cfg["allow"]
                            and re.fullmatch(r"[a-zA-Z0-9_.-]{1,64}", t["name"])
                        )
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
                    return refusal(uid, call, self.options, resource, sent=True)
            except Blocked:
                return refusal(uid, call, self.options, resource, sent=True)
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
        if getattr(args, "live", False):
            from .live import Monitor
            from .session import Session

            bridge.monitor = Monitor(Session(gate), transport)
        try:
            yield bridge
        finally:
            if bridge.pending or gate.pending or any(bridge.streams.values()):
                log.failed = True
            if bridge.monitor:
                bridge.monitor.emit("end")
