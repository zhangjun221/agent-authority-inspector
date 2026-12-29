"""Normalize Python calls as local frames. No MCP client or server required."""

import inspect
import itertools
import json
from contextlib import contextmanager
from functools import wraps
from pathlib import PurePath

from scopecheck.capture import SENSITIVE, capture
from scopecheck.observers import encoded


class Tools:
    def __init__(self, log):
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

    def tool(self, fn=None, *, name=None):
        if fn is None:
            return lambda func: self.tool(func, name=name)
        label = name or getattr(fn, "__name__", None)
        if not isinstance(label, str) or not label or label in self.catalog:
            raise ValueError("Use a unique tool name")
        if inspect.isgeneratorfunction(fn) or inspect.isasyncgenfunction(fn):
            raise TypeError("Wrap a function that consumes the stream")
        sig = inspect.signature(fn)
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

        def begin(args, kw):
            uid = next(self.ids)
            try:
                bound = sig.bind(*args, **kw)
                bound.apply_defaults()
                params = bound.arguments
            except TypeError:
                params = {"positional": args, "keywords": kw}
            self._frame(
                "in", uid, method="tools/call", params=dict(name=label, arguments=self._summary(params))
            )
            return uid

        def finish(uid, ret):
            value = self._summary(ret)
            self._frame(
                "out",
                uid,
                result=dict(structuredContent=value)
                if value is not None
                else {"content": [{"type": "text", "text": "null"}]},
            )
            return ret

        def error(uid, exc):
            self._frame(
                "out",
                uid,
                result=dict(
                    isError=True,
                    structuredContent=dict(
                        exception=type(exc).__name__,
                        denied=isinstance(exc, PermissionError) or getattr(exc, "code", None) in (401, 403),
                    ),
                ),
            )

        @wraps(fn)
        def sync(*args, **kw):
            uid = begin(args, kw)
            try:
                value = fn(*args, **kw)
            except BaseException as exc:
                error(uid, exc)
                raise
            return finish(uid, value)

        @wraps(fn)
        async def asynchronous(*args, **kw):
            uid = begin(args, kw)
            try:
                value = await fn(*args, **kw)
            except BaseException as exc:
                error(uid, exc)
                raise
            return finish(uid, value)

        return (
            asynchronous
            if inspect.iscoroutinefunction(fn) or inspect.iscoroutinefunction(getattr(fn, "__call__", None))
            else sync
        )

    wrap = tool


@contextmanager
def record(out_path, observe=()):
    """Pass wrapped tools to your agent and finish all calls inside this context."""
    with capture(out_path, observe, "python") as log:
        tools = Tools(log)
        try:
            yield tools
        finally:
            tools.closed = True
