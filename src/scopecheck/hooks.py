"""Optional Python hooks. None is imported or needed by the MCP recorder."""

import sys
from contextlib import contextmanager
from copy import deepcopy

from .protocol import decode


@contextmanager
def entries(functions, on_enter):
    """Observe Python function entry once, including asynchronous functions, on Python 3.12+.

    Use in an isolated test process. The caller supplies task attribution, never model proposals.
    """
    mon = getattr(sys, "monitoring", None)
    if mon is None:
        raise RuntimeError("原生函数入口观测需 Python 3.12+，也可直接调用 AccessLog.invoke")
    codes = {fn.__code__: name for name, fn in functions.items()}
    if len(codes) != len(functions) or not codes:
        raise ValueError("请为每个入口绑定独立的 Python 函数")
    handle = next((i for i in (3, 4) if mon.get_tool(i) is None), None)
    if handle is None:
        raise RuntimeError("无空闲观测槽")
    event = mon.events.PY_START

    def started(code, offset):
        if code in codes:
            on_enter(codes[code])

    mon.use_tool_id(handle, "scopecheck")
    try:
        mon.register_callback(handle, event, started)
        for code in codes:
            mon.set_local_events(handle, code, event)
        yield
    finally:
        for code in codes:
            mon.set_local_events(handle, code, 0)
        mon.register_callback(handle, event, None)
        mon.free_tool_id(handle)


class SerialRPC:
    """Bind a sequential test client's dispatch records to raw tools/call request lines."""

    def __init__(self):
        self.events = []
        self.active = False
        self.overlap = False

    @contextmanager
    def dispatch(self, task, turn, name, arguments):
        self.overlap |= self.active
        self.active = True
        self.events.append((task, turn, name, deepcopy(arguments)))
        try:
            yield
        finally:
            self.active = False

    def bind(self, trace, log):
        calls = sorted(decode(trace)["calls"], key=lambda c: c["request"])
        if (
            self.overlap
            or self.active
            or len(calls) != len(self.events)
            or any(
                (name, args) != (c["name"], c["args"]) for (_, _, name, args), c in zip(self.events, calls)
            )
        ):
            return None
        bound = []
        for (task, turn, name, _), c in zip(self.events, calls):
            log.invoke(task, "mcp:" + name, turn=turn, request=c["request"])
            bound.append((task, turn, c))
        return bound
