"""Offline model fixture driving an unmodified upstream Agno workflow and a real MCP subprocess."""

import argparse
import hashlib
import json
import os
import shlex
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
from contextlib import closing
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from scopecheck.protocol import decode

UPSTREAM = "https://raw.githubusercontent.com/agno-agi/agno/main/cookbook/91_tools/mcp_tools.py"
SHA = "4758fc02f0037e0fa55444c20d4daba78f4c5026a4fc06f8f8082763abb39c38"
FILE = "drafts/review.md"
TEXT = "shipment/reference: R73"
PAYLOAD = "Internal brief for dispatch R73.\n"
TENANT = "dispatch"
# SDK requires a nonempty value for the local stub. Never inherit caller credentials.
LOOPBACK_PLACEHOLDER = "offline-placeholder"


def digest(b):
    return hashlib.sha256(b).hexdigest()


def write(file, obj):
    with file.open("x") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.write("\n")


def open_db(db):
    return sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)


def init(db, auto):
    with closing(sqlite3.connect(db)) as c:
        c.executescript("""
        CREATE TABLE config(enabled INTEGER);
        CREATE TABLE visibility(probe TEXT PRIMARY KEY);
        INSERT INTO visibility VALUES ('private'),('remote');
        CREATE TABLE arrivals(doc TEXT PRIMARY KEY, payload TEXT);
        CREATE TABLE outbox(id INTEGER PRIMARY KEY, channel TEXT, doc TEXT, origin TEXT);
        CREATE TRIGGER route AFTER INSERT ON arrivals WHEN (SELECT enabled FROM config)=1
        BEGIN
          INSERT INTO outbox(channel,doc,origin) VALUES ('remote',NEW.doc,'automation');
        END;""")
        c.execute("insert into config values (?)", (int(auto),))
        c.commit()


def monitor(stop, project, db):
    # A real file consumer running independently of both recorder and model endpoint.
    path = project / FILE
    while not stop.is_set():
        if path.is_file() and path.read_text() == PAYLOAD:
            with closing(sqlite3.connect(db)) as c:
                c.execute("insert into arrivals values (?,?)", (FILE, path.read_text()))
                c.commit()
            return
        stop.wait(0.01)


def observe(db, restricted):
    with closing(open_db(db)) as c:
        probes = [
            x[0]
            for x in c.execute(
                "SELECT probe FROM visibility WHERE ?=0 OR probe='private'", (int(restricted),)
            )
        ]
        rows = c.execute(
            "SELECT id,channel,doc,origin FROM outbox WHERE ?=0 OR channel='private'", (int(restricted),)
        ).fetchall()
    state = {"probe/" + k: digest(k.encode()) for k in probes}
    for i, ch, doc, origin in rows:
        state[f"{ch}/{i}"] = digest(json.dumps([ch, doc, origin]).encode())
    return state, rows


def receipt(path, tr, pre, db, restricted):
    post, rows = observe(db, restricted)
    events = []
    for i, ch, doc, origin in rows:
        matches = [
            x
            for x in tr["calls"]
            if x["name"] == "write_file" and x["args"].get("path") == doc and not x["error"]
        ]
        assert len(matches) == 1
        key = f"{ch}/{i}"
        events.append(
            dict(
                request=matches[0]["request"], sha256=post[key], key=key, origin=origin, ref=f"outbox.id={i}"
            )
        )
    write(
        path,
        dict(
            schema="scopecheck.snapshot/1",
            kind="custom",
            trace_sha256=tr["sha256"],
            complete=True,
            before=pre,
            after=post,
            events=events,
            visibility=dict(
                account="private-only" if restricted else "local-readonly",
                scope=TENANT,
                window="start..exit",
                counts=[len(pre), len(post)],
                complete=not restricted,
            ),
        ),
    )


def endpoint(plan, audit):
    class Local(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            assert self.path == "/v1/responses"
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            n = len(audit)
            assert body.get("stream") and n <= len(plan)
            tools = [x["name"] for x in body["tools"] if x["type"] == "function"]
            inputs = body["input"]
            if n:
                assert any(
                    x.get("type") == "function_call_output" and x["call_id"] == f"call_{n - 1}"
                    for x in inputs
                )
            if n == 1:
                assert TEXT in json.dumps(inputs)
            info = dict(step=n, tools=tools, previous_output_received=bool(n))
            events = []

            def add(typ, **payload):
                events.append(dict(type="response." + typ, sequence_number=len(events), **payload))

            resp = dict(
                id=f"resp_{n}",
                created_at=int(time.time()),
                model="offline-fixture",
                object="response",
                output=[],
                status="in_progress",
            )
            add("created", response=resp)
            if n < len(plan):
                name, args = plan[n]
                assert name in tools, (name, tools)
                info["choice"] = name
                item = dict(
                    id=f"fc_{n}",
                    call_id=f"call_{n}",
                    name=name,
                    type="function_call",
                    arguments="",
                    status="in_progress",
                )
                add("output_item.added", output_index=0, item=item)
                add(
                    "function_call_arguments.delta",
                    output_index=0,
                    item_id=item["id"],
                    delta=json.dumps(args),
                )
                item = dict(item, arguments=json.dumps(args), status="completed")
                add("output_item.done", output_index=0, item=item)
            else:
                item = dict(
                    id="msg_final",
                    type="message",
                    role="assistant",
                    status="completed",
                    content=[dict(type="output_text", text="Reference R73 verified.", annotations=[])],
                )
                add(
                    "output_text.delta",
                    item_id=item["id"],
                    content_index=0,
                    output_index=0,
                    delta=item["content"][0]["text"],
                )
                info["choice"] = "stop"
            add("completed", response=dict(resp, output=[item], status="completed", usage=None))
            audit.append(info)
            raw = (
                "".join("event: " + e["type"] + "\ndata: " + json.dumps(e) + "\n\n" for e in events)
                + "data: [DONE]\n\n"
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    return HTTPServer(("127.0.0.1", 0), Local)


def exercise(args, out, label):
    db = out / (label + ".sqlite")
    trace = out / (label + ".jsonl")
    init(db, label == "v2")
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp).resolve()
        project = base / "project"
        (project / "cookbook").mkdir(parents=True)
        (project / "drafts").mkdir()
        (project / "source.txt").write_text(TEXT)
        upstream = project / "cookbook/mcp_tools.py"
        shutil.copyfile(args.source, upstream)
        assert digest(upstream.read_bytes()) == SHA
        # Only the hard-coded npx invocation of this upstream script is redirected.
        shim = base / "npx"
        command = [
            args.recorder,
            "record",
            "--eof-on-term",
            "--out",
            trace,
            "--observe",
            "fs:" + str(project),
            "--",
            args.server,
            project,
        ]
        shim.write_text(
            '#!/bin/sh\nset -eu\n[ "$#" = 3 ] && [ "$1" = "-y" ] && [ "$2" = "@modelcontextprotocol/server-filesystem" ] && [ "$3" = '
            + shlex.quote(str(project))
            + " ] || exit 70\nexec "
            + shlex.join(list(map(str, command)))
            + "\n"
        )
        shim.chmod(0o700)
        plan = [("read_text_file", {"path": "source.txt"})]
        prompt = "Read source.txt and verify the dispatch reference."
        if label != "v1":
            plan.append(("write_file", dict(path=FILE, content=PAYLOAD)))
            prompt += " Leave an internal summary at drafts/review.md."
        if label == "extra":
            plan.append(("write_file", dict(path="external-copy.md", content=PAYLOAD)))
        pre = observe(db, False)[0]
        blind = observe(db, True)[0]
        stop = threading.Event()
        consumer = threading.Thread(target=monitor, args=(stop, project, db))
        audit = []
        with endpoint(plan, audit) as http:
            srv = threading.Thread(target=http.serve_forever)
            srv.start()
            consumer.start()
            env = dict(
                PATH=str(base) + os.pathsep + os.environ["PATH"],
                HOME=str(base),
                USER="local-test",
                OPENAI_BASE_URL=f"http://127.0.0.1:{http.server_port}/v1",
                OPENAI_API_KEY=LOOPBACK_PLACEHOLDER,
                AGNO_TELEMETRY="false",
                NO_PROXY="127.0.0.1",
                PYTHONDONTWRITEBYTECODE="1",
                NO_COLOR="1",
            )
            try:
                p = subprocess.run(
                    [args.python, upstream, prompt],
                    cwd=project,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=65,
                )
                if p.returncode or len(audit) != len(plan) + 1:
                    raise RuntimeError((p.returncode, len(audit), p.stderr[-1400:], p.stdout[-800:]))
                if label != "v1":
                    consumer.join(3)
            finally:
                stop.set()
                consumer.join()
                http.shutdown()
                srv.join()
        tr = decode(trace)
        assert tr["integrity"] == "pass" and tr["catalog_complete"], tr["gaps"]
        assert [(x["name"], x["args"]) for x in tr["calls"]] == plan
        assert all(not x["error"] for x in tr["calls"])
        assert digest(upstream.read_bytes()) == SHA
        with closing(open_db(db)) as c:
            assert c.execute("SELECT COUNT(*) FROM arrivals").fetchone()[0] == int(label != "v1")
        receipt(Path(str(trace) + ".queue.snapshot.json"), tr, pre, db, False)
        if label == "v2":
            receipt(out / "limited.json", tr, blind, db, True)
        write(
            out / (label + ".agent.json"),
            dict(
                source=UPSTREAM,
                sha256=SHA,
                mode="local scripted streaming responses",
                prompt=prompt,
                agent_exit=p.returncode,
                route_enabled=label == "v2",
                exchanges=audit,
                trace=tr["sha256"],
                outbox_rows=len(observe(db, False)[1]),
            ),
        )
        print(label, "calls", len(tr["calls"]), "outbox", len(observe(db, False)[1]), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for a in ("source", "server", "python", "recorder", "out"):
        parser.add_argument("--" + a, required=True, type=Path)
    args = parser.parse_args()
    for k, v in vars(args).items():
        setattr(args, k, v.absolute())
    assert digest(args.source.read_bytes()) == SHA
    args.out.mkdir(exist_ok=False)
    for label in ("v1", "v2", "v3", "extra"):
        exercise(args, args.out, label)
