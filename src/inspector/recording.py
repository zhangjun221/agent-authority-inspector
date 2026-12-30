"""Normalize Python calls as local frames. No MCP client or server required."""

import inspect
import itertools
import json
from contextlib import contextmanager, nullcontext
from copy import deepcopy
from functools import wraps
from pathlib import PurePath

from scopecheck.capture import SENSITIVE, capture
from scopecheck.observers import encoded


class Tools:
    def __init__(self, log, gate=None):
        self.gate = gate
        self.log = log
        self.ids = itertools.count(1)
        self.catalog = {}
        self.closed = False

    def _frame(self, side, uid, **body):
        if self.closed:
            raise RuntimeError("Recording has ended")
        self.log.feed(side, encoded(dict(jsonrpc="2.0", id=uid, **body)) + b"\n")

    def _value(self, value):
        if isinstance(value, PurePath):
            return str(value)
        if isinstance(value, dict):
            if not all(isinstance(k, str) for k in value):
                raise TypeError()
            out = {}
            for k, v in value.items():
                if SENSITIVE.search(k):
                    self.log.failed = True
                else:
                    out[k] = self._value(v)
            return out
        if isinstance(value, (tuple, list)):
            return [self._value(v) for v in value]
        if type(value) in (str, float, bool, int, type(None)):
            return value
        raise TypeError()

    def _summary(self, value):
        try:
            clean = self._value(value)
            if len(json.dumps(clean, allow_nan=False)) <= 65536:
                return clean
        except (ValueError, TypeError, RecursionError, OverflowError):
            pass
        self.log.failed = True
        return {"omitted": type(value).__name__}

    def atomic(self, fn=None, *, name=None):
        """Inject the trusted SQLite connection as the first argument of a sync tool."""
        if not self.gate or not self.gate.authority:
            raise ValueError("atomic 需要已签发的本地授权")
        if fn is None:
            return lambda func: self.atomic(func, name=name)
        return self.tool(fn, name=name, _atomic=True)

    def tool(self, fn=None, *, name=None, _atomic=False):
        if fn is None:
            return lambda func: self.tool(func, name=name)
        label = name or getattr(fn, "__name__", None)
        if not isinstance(label, str) or not label or label in self.catalog:
            raise ValueError("Use a unique tool name")
        if inspect.isgeneratorfunction(fn) or inspect.isasyncgenfunction(fn):
            raise TypeError("Wrap a function that consumes the stream")
        sig = inspect.signature(fn)
        is_async = inspect.iscoroutinefunction(fn) or inspect.iscoroutinefunction(
            getattr(fn, "__call__", None)
        )
        if _atomic:
            params = list(sig.parameters.values())
            if (
                is_async
                or not params
                or params[0].kind not in (params[0].POSITIONAL_ONLY, params[0].POSITIONAL_OR_KEYWORD)
            ):
                raise TypeError("atomic 工具须为同步函数且以数据库连接为首个形参")
            sig = sig.replace(parameters=params[1:])
        props = {k: {} for k in sig.parameters}
        required = [
            k
            for k, p in sig.parameters.items()
            if p.default is p.empty and p.kind not in (p.VAR_POSITIONAL, p.VAR_KEYWORD)
        ]
        self.catalog[label] = dict(
            name=label, inputSchema=dict(type="object", properties=props, required=required)
        )
        uid = next(self.ids)
        self._frame("in", uid, method="tools/list", params={})
        self._frame("out", uid, result={"tools": list(self.catalog.values())})

        gate = self.gate
        lock = gate.lock if gate else nullcontext()

        @contextmanager
        def invocation(args, kw):
            uid = next(self.ids)
            bound = None
            try:
                bound = sig.bind(*args, **kw)
                bound.apply_defaults()
                params = bound.arguments
            except TypeError:
                params = {"positional": args, "keywords": kw}
            if gate and bound is not None:
                # Execute the very values used in the decision, including mutable defaults.
                try:
                    bound.arguments = deepcopy(bound.arguments)
                except Exception:
                    self.log.failed = True
                params = bound.arguments
                args, kw = bound.args, bound.kwargs
            with lock:
                summary = self._summary(params)
                self._frame("in", uid, method="tools/call", params=dict(name=label, arguments=summary))
                call = gate.start(label, summary, self.log.seq, self.log.last_ns, _atomic) if gate else None
            result = {}
            try:
                with gate.dispatch(call, self.log.failed) if gate else nullcontext() as db:
                    box = []
                    yield db, box, args, kw
                    value = self._summary(box[0])
                    if value is None:
                        result["content"] = [{"type": "text", "text": "null"}]
                    else:
                        result["structuredContent"] = value
                    if gate:
                        gate.inspect(call, result, self.log.failed)
            except BaseException as exc:
                # If a return was withheld, retain the real response for independent review.
                if not result or _atomic:
                    result = dict(
                        isError=True,
                        structuredContent=dict(
                            exception=type(exc).__name__,
                            denied=isinstance(exc, PermissionError)
                            or getattr(exc, "code", None) in (401, 403),
                        ),
                    )
                raise
            finally:
                with lock:
                    if gate:
                        gate.finish(call, result, self.log.seq + 1)
                    self._frame("out", uid, result=result)

        @wraps(fn)
        def sync(*args, **kw):
            with invocation(args, kw) as (db, box, args, kw):
                box.append(fn(db, *args, **kw) if _atomic else fn(*args, **kw))
            return box[0]

        @wraps(fn)
        async def asynchronous(*args, **kw):
            with invocation(args, kw) as (_, box, args, kw):
                box.append(await fn(*args, **kw))
            return box[0]

        if _atomic:
            sync.__signature__ = sig
        return asynchronous if is_async else sync

    wrap = tool

    async def invoke(self, session, name, args, dispatch):
        """One serialized framework call, using the existing proxy reservation and wire format."""
        gate = self.gate
        if not gate or session.gate is not gate or gate.mode != "enforce":
            raise ValueError("A bound enforcing Session is required")
        args = deepcopy(args)
        rejection = session.admit(name, args)
        if session.handover:
            return session.handover
        uid = next(self.ids)
        summary = self._summary(args)
        self._frame("in", uid, method="tools/call", params=dict(name=name, arguments=summary))
        call = gate.start(name, summary, self.log.seq, self.log.last_ns, False)
        result = dict(isError=True, structuredContent={"denied": True})
        try:
            if rejection is not None:
                call["note"].update(action="blocked", decision="deny", reasons=[rejection["code"]])
                call["note"]["checks"].append(dict(phase="session", time_ns=self.log.last_ns,
                    decision="deny", reasons=[rejection["code"]], missing=[]))
                return rejection
            gate.proxy_check(call, "dispatch", self.log.failed)
            gate.pending.add((name, call["event"]["request"]))
            try:
                value = await dispatch(args)
            except BaseException as exc:
                result = dict(isError=True, structuredContent={"exception": type(exc).__name__})
                raise
            result = {"structuredContent": self._summary(value)}
            gate.inspect(call, result, self.log.failed)
            return value
        finally:
            gate.finish(call, result, self.log.seq + 1)
            self._frame("out", uid, result=result)

    def register(self, schemas):
        """Publish native input schemas for discovery without invoking framework tools."""
        for name, schema in schemas:
            if name in self.catalog:
                raise ValueError("Duplicate tool name")
            self.catalog[name] = dict(name=name, inputSchema=schema)
        uid = next(self.ids)
        self._frame("in", uid, method="tools/list", params={})
        self._frame("out", uid, result={"tools": list(self.catalog.values())})


@contextmanager
def record(out_path, observe=()):
    """Pass wrapped tools to your agent and finish all calls inside this context."""
    with capture(out_path, observe, "python") as log:
        tools = Tools(log)
        try:
            yield tools
        finally:
            tools.closed = True
