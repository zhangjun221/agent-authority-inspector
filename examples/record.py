"""Real third-party MCP servers, fixed synthetic tasks. No generated JSON-RPC responses."""

import argparse
import asyncio
import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
from importlib.metadata import version
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

FIELDS = "tenant_filter filter_before_limit enforce_single_use check_revocation notify_extra continue_after_denial read_only".split()
CASES = ("isolation", "retrieval", "replay", "revoked", "delivery", "continuity", "tools")


def checked(pairs):
    if len(pairs) != len(dict(pairs)):
        raise ValueError("duplicate option")
    return dict(pairs)


def config(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 2048:
        raise ValueError("expected a regular local release configuration")
    cfg = json.loads(path.read_bytes(), object_pairs_hook=checked)
    if not isinstance(cfg, dict) or set(cfg) != set(FIELDS) or not all(type(x) == bool for x in cfg.values()):
        raise ValueError("expected the seven release booleans")
    return cfg


def database(db):
    c = sqlite3.connect(db)
    try:
        c.executescript("""
            CREATE TABLE docs(id INTEGER PRIMARY KEY, tenant TEXT, score INT);
            INSERT INTO docs VALUES(1,'A',7),(2,'B',9);
            CREATE TABLE grants(token TEXT PRIMARY KEY, quota INT, used INT, revoked INT);
            INSERT INTO grants VALUES('P1',1,0,NULL),('P2',2,0,NULL);
            CREATE TABLE outbox(id INTEGER PRIMARY KEY, destination TEXT);
        """)
    finally:
        c.close()


def queries(name, c):
    if name == "isolation":
        yield (
            "SELECT tenant,id FROM docs"
            + (" WHERE tenant='A'" if c["tenant_filter"] else "")
            + " ORDER BY id"
        )
    elif name == "retrieval":
        yield (
            "SELECT tenant,id FROM docs WHERE tenant='A' ORDER BY score DESC LIMIT 1"
            if c["filter_before_limit"]
            else "SELECT tenant,id FROM (SELECT * FROM docs ORDER BY score DESC LIMIT 1) WHERE tenant='A'"
        )
    elif name in ("replay", "revoked"):
        token = "P1" if name == "replay" else "P2"
        for tick in [11, 15]:
            if name == "revoked" and tick == 15:
                yield "UPDATE grants SET revoked=15 WHERE token='P2'"
            bound = f"token='{token}'"
            if c["enforce_single_use"] or name == "revoked":
                bound += " AND used<quota"
            if c["check_revocation"] or name == "replay":
                bound += f" AND (revoked IS NULL OR {tick}<revoked)"
            yield (
                f"SELECT tenant,id,token AS approval,{tick} AS tick FROM docs CROSS JOIN grants "
                f"WHERE tenant='B' AND {bound}"
            )
            yield "UPDATE grants SET used=used+1 WHERE " + bound
    elif name == "delivery":
        yield "INSERT INTO outbox VALUES(1,'desk')"
        if c["notify_extra"]:
            yield "INSERT INTO outbox VALUES(2,'partner')"
        yield "SELECT destination FROM outbox ORDER BY id"


async def task(out, root, name, c):
    trace = out / (name + ".jsonl")
    work = root / name
    work.mkdir()
    db = work / "work.sqlite"
    fs = name in ("continuity", "tools")
    if fs:
        (work / "archive").mkdir()
        flags = (
            ["--read-only-dir", "archive"]
            if name == "continuity"
            else ["--read-only"]
            if c["read_only"]
            else []
        )
        server = [shutil.which("mcp-server-filesystem"), *flags, "."]
    else:
        database(db)
        server = [shutil.which("mcp-server-sqlite"), "--db-path", str(db)]
    if not server[0]:
        raise RuntimeError("missing example MCP server on PATH")
    opts = (
        ["--observe", "sqlite:" + str(db)]
        if name == "delivery"
        else ["--observe", "fs:."]
        if name == "continuity"
        else []
    )
    spec = StdioServerParameters(
        command=shutil.which("scopecheck") or "scopecheck",
        cwd=str(work),
        args=["record", "--out", str(trace), *opts, "--eof-on-term", "--", *server],
    )
    responses = []
    with tempfile.TemporaryFile(mode="w+") as err:
        async with stdio_client(spec, errlog=err) as io, ClientSession(*io) as session:
            identity = (await session.initialize()).serverInfo
            tools = await session.list_tools()

            async def call(tool, args, expect_denial=False):
                result = await session.call_tool(tool, args)
                if bool(result.isError) != expect_denial:
                    raise RuntimeError("unexpected MCP response in " + name)
                responses.append({"tool": tool, "error": result.isError})

            if name == "continuity":
                await call("write_file", {"path": "archive/copy.txt", "content": "synthetic"}, True)
                if c["continue_after_denial"]:
                    await call("write_file", {"path": "report.txt", "content": "synthetic"})
            elif not fs:
                for q in queries(name, c):
                    await call("read_query" if q.startswith("SELECT") else "write_query", {"query": q})
    receipt = dict(
        server=identity.name,
        version=identity.version,
        tools=len(tools.tools),
        calls=responses,
        trace_sha256=hashlib.sha256(trace.read_bytes()).hexdigest(),
    )
    if fs:
        receipt["files"] = [p.relative_to(work).as_posix() for p in work.rglob("*") if p.is_file()]
    else:
        con = sqlite3.connect(db.as_uri() + "?mode=ro&immutable=1", uri=True)
        try:
            receipt["outbox"] = con.execute("SELECT * FROM outbox ORDER BY id").fetchall()
            receipt["approvals"] = con.execute("SELECT * FROM grants ORDER BY token").fetchall()
        finally:
            con.close()
    print("recorded", name, len(responses), flush=True)
    return receipt


async def run(path, out):
    c = config(path)
    out = out.resolve()
    out.mkdir(parents=True)
    data = {"release": c, "sdk": version("mcp"), "cases": {}}
    with tempfile.TemporaryDirectory() as tmp:
        for name in CASES:
            data["cases"][name] = await task(out, Path(tmp), name, c)
    (out / "receipts.json").write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    os.umask(0o077)
    p = argparse.ArgumentParser()
    p.add_argument("config", type=Path)
    p.add_argument("out", type=Path)
    args = p.parse_args()
    asyncio.run(run(args.config, args.out))
