"""A trusted local receiver fences a delayed request before a fresh human decision."""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from inspector import Approval, recheck
from inspector.continuation import Continuations, ExecutionInbox


def demo(root):
    host = Continuations.create(root / "host.db")
    receiver = ExecutionInbox.create(root / "receiver.db", allow_early=True)
    approved = Approval("publish", "team", "item-7", "r1", 10, 20, {"version": "3"})
    live = dict(action="publish", subject="team", target="item-7", revision="r1",
                authority="active", now=12, facts={"version": "3"})
    print("Changed target:", recheck(approved, **dict(live, target="item-8")).status)
    old = host.request("case-7", approved, "requester")
    if not host.confirm(old, "reviewer", live):
        raise RuntimeError("first review failed")
    delayed = receiver.claim(host, old, live)

    # Cancellation arrives before registration. A missing row alone proves nothing.
    if not receiver.withdraw(host, old, "reviewer"):
        raise RuntimeError("keep pending")
    receiver = ExecutionInbox(receiver.path)
    if receiver.register(delayed) or receiver.start(delayed, live):
        raise RuntimeError("old request escaped the fence")
    print("Delayed registration denied:", host.inspect(old)["state"])

    fresh = host.request("case-7", replace(approved, revision="r2", issued=13), "requester", prior=old)
    current = dict(live, revision="r2", now=14)
    if receiver.claim(host, fresh, current) is not None:
        raise RuntimeError("no automatic reapproval")
    # Simulated independent human decision. Re-read trusted conditions at each step in production.
    if not host.confirm(fresh, "second-reviewer", current):
        raise RuntimeError("new review failed")
    delivery = receiver.claim(host, fresh, current)
    if not receiver.register(delivery) or not receiver.start(delivery, current):
        raise RuntimeError("new request did not start")
    if receiver.start(delivery, current):
        raise RuntimeError("duplicate start")
    print("New approval started once. Effect still requires a receipt:", host.inspect(fresh)["state"])


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        demo(Path(tmp))
