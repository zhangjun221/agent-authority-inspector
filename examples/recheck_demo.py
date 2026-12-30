"""Fence a delayed request, approve once more, then observe an actual local takeover."""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from inspector import Approval, Authority, Session, guard, recheck
from inspector.continuation import Continuations, ExecutionInbox


def demo(root, session):
    host = Continuations.create(root / "approvals.db")
    receiver = ExecutionInbox.create(root / "receiver.db", allow_early=True)
    approved = Approval("publish", "team", "item-7", "r1", 10, 20, {"version": "3"})

    def live(revision="r1", now=12, target="item-7"):
        # Fixed example clock and content. The host must refresh both in a real deployment.
        brief = session.briefing()
        state = brief["state"]
        if state == "active" and "publish" not in brief["active"]:
            state = "unknown"
        return dict(action="publish", subject="team", target=target, revision=revision,
                    authority=state, now=now, facts={"version": "3"})

    print("Changed target:", recheck(approved, **live(target="item-8")).status)
    old = host.request("case-7", approved, "requester")
    if not host.confirm(old, "reviewer", live()):
        raise RuntimeError("first review failed")
    delayed = receiver.claim(host, old, live())

    # The cancellation arrives before registration. A missing row alone proves nothing.
    if delayed is None or not receiver.withdraw(host, old, "reviewer"):
        raise RuntimeError("keep pending")
    receiver = ExecutionInbox(receiver.path)
    if receiver.register(delayed) or receiver.start(delayed, live()):
        raise RuntimeError("old request escaped the fence")
    print("Delayed registration denied:", host.inspect(old)["state"])

    new = replace(approved, revision="r2", issued=13)
    fresh = host.request("case-7", new, "requester", prior=old)
    if receiver.claim(host, fresh, live("r2", 14)) is not None:
        raise RuntimeError("no automatic reapproval")
    # Simulated independent human decision. Only a trusted receiver calls start().
    if not host.confirm(fresh, "second-reviewer", live("r2", 14)):
        raise RuntimeError("new review failed")
    delivery = receiver.claim(host, fresh, live("r2", 15))
    if not receiver.register(delivery) or not receiver.start(delivery, live("r2", 16)):
        raise RuntimeError("new request did not start")
    if receiver.start(delivery, live("r2", 16)):
        raise RuntimeError("duplicate start")
    print("New approval started once. Effect still requires a receipt:", host.inspect(fresh)["state"])

    session.gate.authority.stop("takeover")
    decision = recheck(new, **live("r2", 17))
    if decision.status != "stopped" or host.inspect(fresh)["state"] != "pending":
        raise RuntimeError("takeover must stop future work without settling a dispatched request")
    print("Local takeover:", decision.status, "· original effect still pending")


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        policy = {"allow": ["publish"], "rules": [{"tool": "publish", "max": 1}]}
        auth = Authority.issue(root / "authority.db", "case-7", policy)
        with guard(root / "tools.jsonl", contract=policy, authority=auth) as tools:
            demo(root, Session(tools, obligations=["publish"]))
