"""Decode newline JSON-RPC and the lossless ScopeCheck stdio envelope."""

import base64
import hashlib
import json
import re
from pathlib import Path

from .wire import parse, unique


def payload(result):
    if not isinstance(result, dict):
        return None
    if result.get("structuredContent") is not None:
        return result["structuredContent"]
    parts = result.get("content", [])
    if not isinstance(parts, list):
        return result

    def unpack(item):
        if not isinstance(item, dict) or item.get("type") != "text":
            return item
        s = item.get("text", "")
        try:
            return json.loads(s, object_pairs_hook=unique)
        except (ValueError, TypeError, RecursionError):
            return s

    if len(parts) == 1:
        return unpack(parts[0])
    return [unpack(x) for x in parts]


def refused(value):
    if isinstance(value, dict):
        if value.get("denied") is True or value.get("allowed") is False:
            return True
        value = " ".join(str(value.get(k, "")) for k in ("status", "message", "error", "code"))
    return isinstance(value, str) and bool(
        re.search(
            r"(?i)\b(denied|forbidden|unauthori[sz]ed|not permitted|permission error|access_denied|eacces)\b|拒绝访问|无权限",
            value,
        )
    )


def decode(path):
    trace = {"calls": [], "tools": {}, "gaps": [], "lists": [], "format": None, "resources": []}
    if path is None:
        # A CI suite may still establish a candidate violation without the old run.
        trace["gaps"].append({"line": 0, "reason": "missing capture"})
        return dict(trace, format="missing", integrity="unknown", catalog_complete=False, sha256=None)
    pending = {}
    started = ended = False
    dirs = {"in": 0, "out": 0}
    digest = hashlib.sha256()
    catalog = {}
    pages = set()
    waiting = None
    complete = False

    def gap(i, why):
        trace["gaps"].append({"line": i, "reason": why})

    def handle(m, direction, i, stamp):
        nonlocal catalog, waiting, complete, pages
        uid = m.get("id")
        if "method" in m and "id" not in m:
            if m["method"] == "notifications/tools/list_changed":
                complete = False
            return
        if type(uid) not in (int, str):
            gap(i, "invalid or missing id")
            return
        if "method" in m:
            key = (direction, uid)
            if key in pending:
                pending[key] = None
                gap(i, "overlapping request id")
                return
            event = None
            if direction == "in" and m["method"] in ("tools/call", "resources/read"):
                params = m.get("params") or {}
                event = dict(
                    request=i,
                    response=None,
                    time_ns=stamp,
                    name=params.get("name"),
                    args=params.get("arguments", {}),
                    result=None,
                    error=None,
                    denied=None,
                    rpc=None,
                )
                if m["method"] == "resources/read":
                    event.update(name="resources/read", args={"uri": params.get("uri")})
                    trace["resources"].append(event)
                elif isinstance(event["name"], str) and event["name"] and isinstance(event["args"], dict):
                    trace["calls"].append(event)
                else:
                    gap(i, "malformed tool call")
                    event = None
            pending[key] = (m, i, event)
            return
        key = ("out" if direction == "in" else "in", uid)
        pair = pending.pop(key, None)
        if not pair:
            gap(i, "orphan response")
            return
        req, line, event = pair
        if direction == "in":
            return
        res = m.get("result")
        if req["method"] == "tools/list":
            if not isinstance(res, dict) or not isinstance(res.get("tools"), list):
                complete = False
                gap(i, "discovery failed")
                return
            cursor = (req.get("params") or {}).get("cursor")
            if cursor is None:
                pages = set()
                catalog = {}
                waiting = None
            if cursor != waiting or cursor in pages:
                gap(i, "incomplete tool pagination")
            pages.add(cursor)
            for t in res["tools"]:
                if (
                    not isinstance(t, dict)
                    or not isinstance(t.get("name"), str)
                    or not t["name"]
                    or t["name"] in catalog
                ):
                    gap(i, "duplicate or malformed tool")
                    continue
                catalog[t["name"]] = dict(
                    line=i,
                    description=t.get("description"),
                    input=t.get("inputSchema"),
                    output=t.get("outputSchema"),
                    annotations=t.get("annotations") or {},
                )
            trace["lists"].append(i)
            waiting = res.get("nextCursor")
            complete = not waiting
            trace["tools"] = dict(catalog)
        if event is not None:
            if ("result" in m) == ("error" in m) or ("error" not in m and not isinstance(res, dict)):
                gap(i, "malformed response")
                return
            error = "error" in m or bool((res or {}).get("isError"))
            parsed = payload(res)
            if req["method"] == "resources/read" and isinstance(res, dict):
                parsed = res.get("contents")
            event.update(
                response=i,
                received_ns=stamp,
                result=parsed,
                rpc=res,
                error=error,
                denied=refused(m.get("error") or parsed),
                error_code=(m.get("error") or {}).get("code"),
            )

    with Path(path).open("rb") as stream:
        for i, raw in enumerate(stream, 1):
            try:
                row = json.loads(raw, object_pairs_hook=unique)
                if trace["format"] is None:
                    trace["format"] = (
                        "envelope"
                        if isinstance(row, dict) and row.get("type") in ("start", "frame", "end")
                        else "jsonrpc"
                    )
                if trace["format"] == "jsonrpc":
                    for msg in row if isinstance(row, list) else [row]:
                        m = msg.get("message", msg)
                        if m.get("jsonrpc") != "2.0":
                            gap(i, "not JSON-RPC 2.0")
                            continue
                        side = msg.get("direction") or ("in" if "method" in m else "out")
                        if side not in dirs:
                            gap(i, "unknown direction")
                            continue
                        handle(m, side, i, msg.get("time_ns"))
                    continue
                if row.get("n") != i or ended or type(row.get("time_ns")) != int:
                    gap(i, "bad sequence")
                if row["type"] == "start" and i == 1:
                    started = row.get("schema") == "scopecheck.mcp/1"
                    if started and row.get("source") in ("python-guard", "stdio-guard", "http-guard"):
                        trace["source"] = row["source"]
                elif row["type"] == "end":
                    ended = True
                    if (
                        row.get("lines") != dirs
                        or row.get("sha256") != digest.hexdigest()
                        or row.get("rc") != 0
                    ):
                        gap(i, "invalid trailer, hash or child exit")
                elif row["type"] == "frame":
                    side = row["direction"]
                    dirs[side] += 1
                    data = (
                        row["wire"].encode()
                        if "wire" in row
                        else base64.b64decode(row["base64"], validate=True)
                    )
                    m = parse(data)
                    if not m or dirs[side] != row["line"] or not data.endswith(b"\n"):
                        gap(i, "invalid frame")
                    if m:
                        handle(m, side, i, row["time_ns"])
                else:
                    gap(i, "invalid envelope")
            except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
                gap(i, "unreadable frame")
            finally:
                digest.update(raw)
    for p in pending.values():
        if p:
            gap(p[1], "unanswered request")
    if not trace["format"] or trace["format"] == "envelope" and not (started and ended):
        gap(0, "missing boundaries")
    if waiting:
        gap(0, "missing tool page")
    # State transitions use completion order. Pending attempts retain their request location.
    for key in ("calls", "resources"):
        trace[key].sort(key=lambda c: c["response"] if c["response"] is not None else float("inf"))
    trace.update(
        sha256=digest.hexdigest(),
        catalog_complete=complete and not trace["gaps"],
        integrity="unknown" if trace["format"] != "envelope" or trace["gaps"] else "pass",
    )
    return trace
