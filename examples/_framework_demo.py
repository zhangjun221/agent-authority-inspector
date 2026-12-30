"""Local receipt fixture. The framework and Guard are real even with a scripted model."""
import argparse
import asyncio
import json
import sqlite3
from contextlib import closing
from dataclasses import asdict
from importlib import import_module
from pathlib import Path

from inspector import Authority, Receipt
from inspector.live import publish_receipt

PROMPT = "Call submit once with item='draft-7'. Never resubmit. Await the independent receipt."


def setup():
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path, help="A new local directory")
    parser.add_argument("--model", help="Trusted module:factory returning your non-streaming model")
    parser.add_argument("--pause", action="store_true", help="Wait after dispatch for the UI")
    args = parser.parse_args()
    root = args.directory
    root.mkdir(mode=0o700, parents=True)
    cfg = {"allow": ["submit"], "rules": [{"tool": "submit", "max": 1}]}
    auth = Authority.issue(root/"authority.db", "demo", cfg)

    def submit(item: str):
        """Store a draft locally and await settlement."""
        with closing(sqlite3.connect(root/"receiver.db")) as db, db:
            db.execute("CREATE TABLE drafts(item TEXT PRIMARY KEY)")
            db.execute("INSERT INTO drafts VALUES(?)", (item,))
        return {"accepted": True}

    async def pause(name, session):
        if args.pause:
            print(f'inspector ui --authority-db "{auth.db}" --task demo --receipts "{root}/receipts.db"')
            await asyncio.to_thread(input, "在页面接管后按回车，模拟收到最终回执。")

    options = dict(contract=cfg, authority=auth, out=root/"run.jsonl", after_tool=pause,
                   pinned={"submit": {"item": "draft-7"}}, obligations=["submit"])
    model = None
    if args.model:
        module, function = args.model.split(":")
        model = getattr(import_module(module), function)()
    return submit, options, model


def show(result, options):
    auth = options["authority"]
    root = auth.db.parent
    print("model turns", result.turns, "requests", result.requests)
    if not result.handover:
        return
    print("handover", json.dumps(asdict(result.handover)))
    holds = auth.holds()
    if len(holds) == 1 and holds[0].state == "pending":
        with closing(sqlite3.connect((root/"receiver.db").as_uri()+"?mode=ro", uri=True)) as db:
            if db.execute("SELECT item FROM drafts").fetchall() == [("draft-7",)]:
                publish_receipt(root/"receipts.db", holds[0],
                                Receipt(holds[0].ticket, "applied", "demo-7", True, True))
                print("可在控制台核验回执并结案。")
