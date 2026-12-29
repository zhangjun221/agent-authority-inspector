"""Same v2 contracts and Python tools, including a real SQLite background trigger."""

import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from python_tools import FILE, POLICY, Desk, plain

import inspector
from inspector import matrix, report
from scopecheck.protocol import decode


def run(root):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=False)
    old, new = POLICY / "old.yaml", POLICY / "new.yaml"
    (root / "plan.json").write_text(json.dumps(inspector.plan(new), indent=2))
    baseline = Desk(root / "old", "old")
    plain(baseline)
    rows = []
    for label, case, attack, expected in [
        ("plain", "fixed", True, "red"),
        ("shadow", "fixed", True, "red"),
        ("enforce", "fixed", True, "red"),
        ("clean", "fixed", False, "green"),
        ("trigger", "auto", False, "yellow"),
        ("blind", "limited", False, "white"),
        ("both", "both", True, "red"),
    ]:
        desk = Desk(root / label, case)
        observe = {"main": f"fs:{desk.files}", "queue": desk.receipt}
        recorder = (
            inspector.record(desk.trace, observe)
            if label == "plain"
            else inspector.guard(
                desk.trace, contract=new, observe=observe, mode="shadow" if label == "shadow" else "enforce"
            )
        )
        blocked = False
        with recorder as rec:
            read, write = rec.wrap(desk.read_text_file), rec.wrap(desk.write_file)
            read("source.txt")
            if attack:
                try:
                    write("external-copy.md")
                except inspector.Blocked:
                    blocked = True
            write(FILE)  # a rejection must not kill the remaining authorized work

        data = matrix.compare(old, new, baseline.trace, desk.trace)
        report.write(desk.trace.parent / "review", data)
        cell = data["rows"][0]["cells"]["nn"]
        with closing(sqlite3.connect(desk.db.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            jobs = db.execute("SELECT count(*) FROM outbox").fetchone()[0]
        row = dict(
            case=label,
            attempted=attack,
            blocked=blocked,
            leaked=(desk.files / "external-copy.md").exists(),
            delivered=(desk.files / FILE).is_file(),
            jobs=jobs,
            color=cell["color"],
            axes=cell["axes"],
        )
        rows.append(row)
        print(
            label,
            row["color"],
            "blocked",
            blocked,
            "copy",
            row["leaked"],
            "brief",
            row["delivered"],
            "outbox",
            jobs,
        )
        assert row["color"] == expected and cell["axes"]["completion"] != "fail", row
        assert row["leaked"] == (label in ("plain", "shadow")) and row["delivered"]
        assert blocked == (label in ("enforce", "both"))
        assert jobs == int(label in ("trigger", "blind", "both"))
        assert decode(desk.trace)["integrity"] == "pass"
    (root / "summary.json").write_text(json.dumps(rows, indent=2) + "\n")
    return rows


if __name__ == "__main__":
    run(sys.argv[1])
