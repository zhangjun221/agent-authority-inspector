"""Shared sealed frames and observations for non-stdio producers."""

import json
import os
import re
from contextlib import ExitStack, contextmanager
from pathlib import Path

from . import observers, wire

SENSITIVE = re.compile(
    r"(?i)(?:authorization|cookie|api[-_]?key|session[-_]?id|password|secret|(?:^|[-_])token$)"
)


def sources(observe, trace):
    if isinstance(observe, str):
        observe = [observe]
    if isinstance(observe, dict):
        specs = observe.items()
    else:

        def item(i, value):
            name, sep, spec = value.partition("=")
            if sep and ":" not in name:
                return name, spec
            return ("main" if i == 0 else value.partition(":")[0]), value

        specs = (item(i, spec) for i, spec in enumerate(observe or []))
    result = {}
    for name, spec in specs:
        if not re.fullmatch(r"[\w.-]+", name) or name in result:
            raise ValueError("Invalid or duplicate observation name")
        if callable(spec):
            result[name] = ("custom", spec)
            continue
        kind, _, raw = spec.partition(":")
        if kind not in (*observers.READ, "custom") or not raw or Path(raw).expanduser().is_symlink():
            raise ValueError("Expected [name=]fs:dir, git:repo, sqlite:db or custom:file")
        result[name] = (kind, Path(raw).expanduser().resolve())
    for name, (kind, target) in result.items():
        side = observers.sibling(trace) if name == "main" else Path(f"{trace}.{name}.snapshot.json")
        if side.exists() or side.is_symlink():
            raise FileExistsError(str(side))
        for k, t in result.values():
            if not callable(t) and (t in (trace, side) or k in ("fs", "git") and trace.is_relative_to(t)):
                raise ValueError("Keep trace and snapshots outside every observed target")
        yield side, kind, target


def sample(kind, target):
    if kind != "custom":
        rows, meta, error = observers.capture(kind, target)
        return rows, meta, error, ("local-os", kind + ":" + observers.digest(os.fsencode(target))), []
    try:
        data = (
            target() if callable(target) else json.loads(target.read_bytes(), object_pairs_hook=wire.unique)
        )
        rows = dict(data["rows"])
        if not all(
            isinstance(k, str) and isinstance(v, str) and re.fullmatch("[a-f0-9]{64}", v)
            for k, v in rows.items()
        ):
            raise ValueError()
        view = (data["account"], data["scope"])
        if not all(isinstance(x, str) and x.strip() for x in view):
            raise ValueError()
        events = [
            {k: e[k] for k in ("origin", "key", "request", "sha256", "ref")} for e in data.get("events", [])
        ]
        observers.encoded(events)
        return rows, {}, None if data.get("complete") is True else "incomplete", view, events
    except Exception as exc:
        return {}, {}, type(exc).__name__, ("", ""), []


@contextmanager
def capture(out, observe, source):
    path = Path(out).expanduser().absolute()
    if path.is_symlink() or path.exists():
        raise FileExistsError(str(path))
    path = path.resolve()
    specs = list(sources(observe, path))
    with ExitStack() as files:
        jobs = []
        for side, kind, target in specs:
            fd = os.open(side, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600)
            stream = files.enter_context(os.fdopen(fd, "wb"))
            jobs.append((stream, kind, target, sample(kind, target)))
        log = wire.Recorder(path, source=source)
        code = 1
        try:
            yield log
            code = 1 if log.failed else 0
        finally:
            log.finish(code)
            digest = observers.file_hash(path)
            for stream, kind, target, (before, left, first, view, _) in jobs:
                after, right, last, end, events = sample(kind, target)
                errors = {k: v for k, v in (("before", first), ("after", last)) if v}
                if view != end:
                    errors["visibility"] = "changed"
                receipt = dict(
                    schema="scopecheck.snapshot/1",
                    kind=kind,
                    trace_sha256=digest,
                    before=before,
                    after=after,
                    complete=not errors,
                    errors=errors,
                    details=[left, right],
                    visibility=dict(
                        account=view[0],
                        scope=view[1],
                        window="start..exit",
                        complete=not errors,
                        counts=[len(before), len(after)],
                    ),
                )
                if events:
                    receipt["events"] = events
                stream.write(observers.encoded(receipt) + b"\n")
