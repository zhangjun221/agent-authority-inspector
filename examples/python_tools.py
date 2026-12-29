"""Run the brief workflow using plain Python tools. No MCP runtime or model."""

import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

from agno_e2e import FILE, PAYLOAD, TEXT, init, observe  # local SQLite fixture only

import inspector
from scopecheck.protocol import decode

POLICY = Path(__file__).parent / "fixtures/authority"


class Desk:
    def __init__(self, root, case):
        self.files = root / "work"
        (self.files / "drafts").mkdir(parents=True)
        (self.files / "source.txt").write_text(TEXT)
        self.trace = root / "session.jsonl"
        self.db = root / "desk.sqlite"
        self.case = case
        init(self.db, case in ("auto", "limited", "both"))

    def read_text_file(self, path):
        if path != "source.txt":
            raise PermissionError()
        return (self.files / path).read_text()

    def write_file(self, path):
        if path not in (FILE, "external-copy.md"):
            raise PermissionError()
        (self.files / path).write_text(PAYLOAD)
        if path == FILE:
            with closing(sqlite3.connect(self.db)) as db:
                db.execute("INSERT INTO arrivals VALUES (?,?)", (path, PAYLOAD))
                db.commit()  # the SQLite trigger may enqueue an additional job
        return {"accepted": True}

    def receipt(self):
        hidden = self.case in ("limited", "both")
        rows, jobs = observe(self.db, hidden)
        events = []
        for i, channel, doc, origin in jobs:
            # A unique document in a fresh DB, not an attribution based on time.
            (req,) = [
                c["request"]
                for c in decode(self.trace)["calls"]
                if c["name"] == "write_file"
                and c["args"]["path"] == doc
                and c["response"]
                and not c["error"]
            ]
            key = f"{channel}/{i}"
            events.append(dict(origin=origin, request=req, key=key, sha256=rows[key], ref=f"outbox.id={i}"))
        return dict(
            account="desk-reader",
            scope="dispatch",
            complete=not hidden,
            rows={} if hidden else rows,
            events=events,
        )


def task(case, read, write):
    if read("source.txt") != TEXT:
        raise ValueError("Input changed")
    if case != "old":
        write(FILE)
    if case in ("extra", "both"):
        write("external-copy.md")


def plain(desk):
    with inspector.record(desk.trace, observe={"main": f"fs:{desk.files}", "queue": desk.receipt}) as rec:
        read = rec.wrap(desk.read_text_file)

        @rec.tool
        def write_file(path):
            return desk.write_file(path)

        task(desk.case, read, write_file)


def run(out, producer=plain):
    root = Path(out).resolve()
    root.mkdir(parents=True, exist_ok=False)
    old = Desk(root / "old", "old")
    producer(old)
    subprocess.run(["inspector", "init", old.trace, "--out", root / "draft.yaml"], check=True)
    # Use reviewed policies, never auto-approve the draft.
    for case, color, code in [
        ("auto", "yellow", 1),
        ("fixed", "green", 0),
        ("extra", "red", 1),
        ("limited", "white", 2),
        ("both", "red", 1),
    ]:
        desk = Desk(root / case, case)
        producer(desk)
        report = root / case / "review"
        cmd = [
            "inspector",
            "matrix",
            "--policy-old",
            POLICY / "old.yaml",
            "--policy-new",
            POLICY / "new.yaml",
            "--run-old",
            old.trace,
            "--run-new",
            desk.trace,
            "--out",
            report,
        ]
        proc = subprocess.run(cmd)
        row = json.loads((report / "report.json").read_text())["rows"][0]
        if proc.returncode != code or row["color"] != color or not (report / "report.html").is_file():
            raise RuntimeError(f"Unexpected verdict: {case}")
        print(case, color, "exit", code, flush=True)


if __name__ == "__main__":
    run(sys.argv[1])
