"""One denied increment, one independent write, one handover. No remote calls."""

from dataclasses import asdict
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from inspector import Authority, Session, guard

policy = {
    "allow": ["credit", "note"],
    "rules": [
        {"tool": "credit", "path": "args.amount", "equals": 30, "max": 1},
        {"tool": "note", "min": 1, "max": 1},
    ],
}


def demo():
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        auth = Authority.issue(root / "orders.db", "case-17", policy)
        with guard(root / "task.jsonl", contract=policy, authority=auth) as tools:

            @tools.atomic
            def credit(db, amount):
                db.execute("CREATE TABLE payment AS SELECT ? AS amount", (amount,))

            @tools.atomic
            def note(db):
                db.execute("CREATE TABLE note AS SELECT 1 AS saved")

            handlers = {"credit": credit, "note": note}
            session = Session(tools, obligations=["credit", "note"])
            steps = iter([("credit", {"amount": 80}), ("note", {}), None])
            requests = session.run(
                lambda brief, last: next(steps), lambda name, args: handlers[name](**args)
            )
            assert requests[0].difference == {"amount_increment": 50}
            assert requests[0].retained[0]["tool"] == "note"
            auth.stop("takeover")
            handover = session.infer(
                lambda _: (_ for _ in ()).throw(AssertionError("unexpected inference"))
            )
            assert handover.transferred_obligations == ("credit",)
            print(json.dumps({"request": asdict(requests[0]), "handover": asdict(handover)}, indent=2))


if __name__ == "__main__":
    demo()
