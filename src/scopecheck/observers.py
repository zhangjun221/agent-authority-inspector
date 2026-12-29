"""Read-only net-state observers. Only the recorder writes the trace and its sibling."""

import hashlib
import json
import os
import re
import sqlite3
import stat
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import quote

from . import wire


class Incomplete(Exception):
    pass


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def stamp(info):
    return info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def file_hash(p):
    info = p.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise Incomplete("symlink or non-regular file")
    with os.fdopen(os.open(p, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)), "rb") as f:
        if stamp(os.fstat(f.fileno())) != stamp(info):
            raise Incomplete("file changed during open")
        h = hashlib.sha256()
        for block in iter(lambda: f.read(131072), b""):
            h.update(block)
        if stamp(os.fstat(f.fileno())) != stamp(info) or stamp(p.lstat()) != stamp(info):
            raise Incomplete("file changed during scan")
        return h.hexdigest()


def fs(root):
    rows = {}

    def visit(folder):
        meta = folder.lstat()
        if not stat.S_ISDIR(meta.st_mode):
            raise Incomplete("expected ordinary directory")
        for p in sorted(folder.iterdir()):
            if stat.S_ISDIR(p.lstat().st_mode):
                visit(p)
            else:
                rows[p.relative_to(root).as_posix()] = file_hash(p)
        if stamp(meta) != stamp(folder.lstat()):
            raise Incomplete("directory changed during scan")

    visit(root)
    return rows, {"files": len(rows)}


def git(root):
    # Never refresh the index, execute fsmonitor, or invoke a repository's text/clean filters.
    env = dict(
        PATH=os.environ["PATH"],
        LC_ALL="C",
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_OPTIONAL_LOCKS="0",
        GIT_NO_LAZY_FETCH="1",
        GIT_TERMINAL_PROMPT="0",
        GIT_ALLOW_PROTOCOL="",
    )

    def run(*args, optional=False):
        p = subprocess.run(
            [
                "git",
                "--no-optional-locks",
                "-c",
                "core.fsmonitor=false",
                "-c",
                "core.untrackedCache=false",
                "-C",
                str(root),
                *args,
            ],
            env=env,
            capture_output=True,
            timeout=15,
        )
        if p.returncode and not (optional and p.returncode == 1):
            raise Incomplete("git read failed")
        return p.stdout

    if Path(os.fsdecode(run("rev-parse", "--show-toplevel").rstrip(b"\n"))).resolve() != root:
        raise Incomplete("expected repository root")
    if run("config", "--get-regexp", r"^filter\..*\.(clean|process|smudge)$", optional=True):
        raise Incomplete("configured git filters")

    def paths(*args):
        return [x.decode("utf8") for x in run(*args).split(b"\0") if x]

    def status():
        return paths(
            "status",
            "--porcelain=v1",
            "-z",
            "--no-renames",
            "--untracked-files=all",
            "--ignore-submodules=all",
        )

    def index():
        out = {}
        for entry in paths("ls-files", "--stage", "-z"):
            data, path = entry.split("\t", 1)
            if not data.endswith(" 0") or not data.startswith("100"):
                raise Incomplete("unmerged entries, links or submodules")
            out[path] = data
        return out

    def head():
        return run("rev-parse", "--quiet", "--verify", "HEAD", optional=True).decode().strip()

    commit, staged, state = head(), index(), status()
    base = {}
    if commit:
        for entry in paths("ls-tree", "-r", "-z", commit):
            token, path = entry.split("\t", 1)
            base[path] = token
    changed = paths(
        "diff",
        "--no-ext-diff",
        "--no-textconv",
        "--ignore-submodules=all",
        "--no-renames",
        "--name-only",
        "-z",
    )
    cached = paths(
        "diff",
        "--cached",
        "--no-ext-diff",
        "--no-textconv",
        "--ignore-submodules=all",
        "--no-renames",
        "--name-only",
        "-z",
    )
    tracked = set(base) | set(staged) | set(paths("ls-files", "--others", "--exclude-standard", "-z"))
    rows = {}
    for path in sorted(tracked):
        p = root / path
        if p.resolve() != p or not p.is_relative_to(root):
            raise Incomplete("symlink in worktree")
        try:
            mode = p.lstat().st_mode
        except FileNotFoundError:
            mode = None
        if mode is None and path not in staged:
            continue
        work = [mode, file_hash(p)] if mode else None
        rows[path] = digest(encoded([work, staged.get(path), base.get(path)]))
    if (commit, staged, state) != (head(), index(), status()):
        raise Incomplete("repository changed during scan")
    return rows, dict(head=commit, status=state, unstaged=changed, staged=cached)


def sql_value(value):
    if isinstance(value, bytes):
        return {"bytes": value.hex()}
    return value


def ident(name):
    return '"' + name.replace('"', '""') + '"'


def sqlite(db):
    def check():
        if not stat.S_ISREG(db.lstat().st_mode):
            raise Incomplete("expected regular database")
        for suffix in ("-wal", "-journal"):
            aux = Path(str(db) + suffix)
            if aux.is_symlink() or (aux.exists() and aux.stat().st_size):
                raise Incomplete("live WAL or rollback journal")
        return stamp(db.stat())

    start = check()
    if not db.stat().st_size:
        raise Incomplete("empty database file")
    cx = sqlite3.connect(db.as_uri() + "?mode=ro&immutable=1", uri=True, timeout=0)
    rows, tables = {}, {}
    try:
        cx.execute("PRAGMA query_only=ON")
        cx.execute("PRAGMA trusted_schema=OFF")
        cx.execute("BEGIN")
        defs = cx.execute("SELECT name,sql FROM sqlite_schema WHERE type='table' ORDER BY name").fetchall()
        for name, ddl in defs:
            if name.lower().startswith("sqlite_"):
                continue
            if not ddl or re.match(r"CREATE\s+VIRTUAL", ddl, re.I):
                raise Incomplete("virtual table")
            table = quote(name, safe="")
            rows["table/" + table] = digest(ddl.encode())
            fields = list(cx.execute("PRAGMA table_xinfo(" + ident(name) + ")"))
            names = [x[1] for x in fields if x[6] != 1]
            pk = [names.index(x[1]) for x in sorted(fields, key=lambda x: x[5]) if x[5]]
            select = ",".join(ident(x) for x in names)
            if not pk:
                alias = next(
                    (x for x in ("rowid", "oid", "_rowid_") if x not in {n.lower() for n in names}), None
                )
                if not alias:
                    raise Incomplete("no stable row key")
                select = alias + "," + select
                pk = [0]
                key_kind = "rowid"
            else:
                key_kind = "pk"
            count = 0
            for raw in cx.execute("SELECT " + select + " FROM " + ident(name)):
                values = [sql_value(v) for v in raw]
                key = [values[n] for n in pk]
                k = "row/" + table + "/" + digest(encoded(key))
                if None in key or k in rows:
                    raise Incomplete("ambiguous row identity")
                rows[k] = digest(encoded(values))
                count += 1
            tables[table] = {"rows": count, "key": key_kind}
    finally:
        cx.close()
    if start != check():
        raise Incomplete("database changed during scan")
    return rows, {"tables": tables}


READ = {"fs": fs, "git": git, "sqlite": sqlite}


def capture(kind, target):
    try:
        rows, meta = READ[kind](target)
        return rows, meta, None
    except (
        OSError,
        ValueError,
        sqlite3.Error,
        Incomplete,
        subprocess.SubprocessError,
        RecursionError,
    ) as exc:
        return {}, {}, str(exc) if isinstance(exc, Incomplete) else type(exc).__name__


def sibling(trace):
    return Path(str(trace) + ".snapshot.json")


def record(cmd, out, spec, eof):
    kind, sep, path = spec.partition(":")
    if kind not in READ or not sep or not path or not cmd:
        raise ValueError("指定 fs:目录、git:仓库根目录 或 sqlite:文件，随后使用 -- 服务命令")
    if not out:
        out = f"scopecheck-{time.time_ns()}.jsonl"
        print("ScopeCheck 录包 " + out, file=sys.stderr)
    raw = Path(path).expanduser().absolute()
    target = raw.resolve()
    trace = Path(out).resolve()
    snap = sibling(trace)
    if raw.is_symlink() or (kind != "sqlite" and trace.is_relative_to(target)) or target in (trace, snap):
        raise ValueError("请使用真实目标路径，并将录包放在观测范围外")
    if trace.exists() or snap.exists() or Path(out).is_symlink():
        raise ValueError("录包或快照已存在")
    # Reserve the sidecar before launch. An interrupted recorder leaves no valid receipt.
    fd = os.open(snap, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "wb") as dest:
        before, left, first = capture(kind, target)
        code = wire.record(cmd, out, eof)
        after, right, last = capture(kind, target)
        errors = {k: v for k, v in [("before", first), ("after", last)] if v}
        data = dict(
            schema="scopecheck.snapshot/1",
            kind=kind,
            trace_sha256=file_hash(trace),
            before=before,
            after=after,
            complete=not errors,
            errors=errors,
            details=[left, right],
            visibility={
                "account": "local-os",
                "scope": kind+":"+digest(os.fsencode(target)),
                "window": "start..exit",
                "complete": not errors,
                "counts": [len(before),len(after)],
            },
        )
        dest.write(encoded(data) + b"\n")
        if errors:
            print("ScopeCheck 外部核验 Unknown", errors, file=sys.stderr)
        return code
