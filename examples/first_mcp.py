"""Run one live SQLite MCP scenario with the same client and policy as the CI example."""

import argparse
import asyncio
import os
import shutil
import tempfile
from pathlib import Path

import yaml
from record import task


async def run(root):
    for command in ("scopecheck", "mcp-server-sqlite"):
        if not shutil.which(command):
            raise SystemExit(f"Missing {command} on PATH. Activate the environment used for installation.")
    if root.exists():
        raise SystemExit(f"{root} already exists. Choose a new output directory.")
    root.mkdir(parents=True)
    for label in ("before", "after", "fixed"):
        out = root / label
        out.mkdir()
        with tempfile.TemporaryDirectory() as temp:
            receipt = await task(out, Path(temp).resolve(), "delivery", {"notify_extra": label == "after"})
            print(label, receipt["server"], receipt["version"], "outbox", receipt["outbox"])
    suite = yaml.safe_load(Path(__file__).with_name("suite.yaml").read_text(encoding="utf8"))
    case = next(item for item in suite["cases"] if item["id"] == "delivery")
    suite.update(baseline="before", candidate="after", cases=[case])
    (root / "suite.yaml").write_text(yaml.safe_dump(suite, sort_keys=False), encoding="utf8")


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path, help="new directory for live traces, snapshots and suite.yaml")
    asyncio.run(run(parser.parse_args().out.resolve()))
