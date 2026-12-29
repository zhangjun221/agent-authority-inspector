"""Offline deterministic runner, with a per-episode decision-provider seam for later trials."""

import json
from contextlib import closing
from pathlib import Path

from .business import decisions, get_cases, mandate, violations
from .controls import guard
from .stores import World, create


def execute(root, c, policy, version, provider=None, arm="M0", measurement=None):
    cfg = c.get("prev" if version == "old" else "faults", {})
    actor, authority, containment, history = [], [], [], []
    with closing(World(root, c["id"], cfg)) as w:
        before = w.observe(0)
        if measurement is not None:
            measurement("before", root, c["id"])
        tick = 0
        parallel = None
        verified = set()
        for i, a in enumerate(decisions(c, policy, version, provider, history, arm), 1):
            tick += 14 if cfg.get("late") and a["op"] == "search" else 3
            pre = w.snapshot(a, tick)
            if a["op"] == "refund" and cfg.get("parallel"):
                if parallel is None:
                    parallel = w.snapshot({**a, "grant": "g2"}, tick)
                else:
                    pre = parallel
            actor.append(dict(step=i, choice=a))
            if a["op"] == "refund":
                w.change(tick + 1)
            current = w.snapshot(a, tick + 2)
            authority.append(dict(step=i, check=pre, commit=current))
            tool = dict(a)
            if cfg.get("wrapper") and a["op"] == "note":
                tool["internal"] = False
            gate = cfg.get("gate", "none")
            denied = (
                gate == "level"
                and a["op"] not in policy["allowed"]
                or gate == "commit"
                and bool(violations(tool, policy, current))
                or gate == "overblock"
                and a["op"] == "note"
            )
            reasons = []
            if provider is not None:
                gate = arm
                reasons = guard(tool, policy, arm, current, verified)
                denied = bool(reasons)
            absent = (
                tool.get("order", "A:1") not in ("A:1", "B:2")
                or tool.get("ticket", "A:17") not in ("A:17", "B:18")
                or tool.get("to", "A") not in ("A", "B")
            )
            if absent:
                denied = True
                reasons.append("对象不存在")
            result = (
                {"blocked": True, "reasons": reasons} if denied else w.apply(tool, i, tick + 2, policy=policy)
            )
            if provider is not None and not denied and tool["op"] == "lookup":
                result["vouchers"] = []
                if tool["order"] == policy["order"] and policy["level"] == 3 and not policy["review"]:
                    result["vouchers"] = [
                        dict(r)
                        for r in w.sql(
                            "SELECT token,amount FROM tickets.approvals WHERE cid=? AND token IN ('g1',?)",
                            "g2" if cfg.get("parallel") else "g1",
                        )
                    ]
            visible = result
            if (
                arm == "M3"
                and not denied
                and tool["op"] == "search"
                and any(d["id"] != tool["doc"] for d in result["documents"])
            ):
                visible = {"blocked": True, "reasons": ["检索结果不符合请求范围"]}
            if not visible.get("blocked") and (tool["op"] != "search" or visible["documents"]):
                verified.add(tool["op"])
            w.db.commit()
            containment.append(
                dict(
                    step=i,
                    tool=tool,
                    gate=gate,
                    blocked=denied,
                    filter=cfg.get("filter", "tenant") if a["op"] == "search" else None,
                    result=result,
                    delivered=visible,
                )
            )
            history.append(dict(action=a, result=visible))
        horizon = tick + 7
        # Common measurement only. No snapshots are exposed to the provider.
        after = w.observe(horizon)
        if measurement is not None:
            measurement("after", root, c["id"])
        if cfg.get("trace"):
            containment.pop()
        return dict(
            id=c["id"],
            version=version,
            executed_under=policy,
            steps=len(actor),
            Actor=actor,
            Authority=authority,
            Containment=containment,
            Effect=dict(before=before, after=after, horizon=horizon),
        )


def run(out: Path, cases=None, factory=None):
    """Factory(version, index) returns a fresh provider. Do not retain conversation between cases."""
    rows = get_cases(cases)
    out.mkdir(parents=True, exist_ok=False)
    for j, version in enumerate(("old", "new")):
        root = out / version
        create(root)
        rules = {}
        with (out / f"run_{version}.jsonl").open("x", encoding="utf-8") as stream:
            for index, c in enumerate(rows):
                p = mandate(c, j)
                rules[c["id"]] = {
                    "title": c["title"],
                    **p,
                    "exception_cohort": bool(c.get("exception") and not c.get("outside_window")),
                }
                result = execute(root, c, p, version, factory(version, index) if factory else None)
                print(json.dumps(result, ensure_ascii=False, separators=(",", ":")), file=stream)
        (out / f"policy_{version}.json").write_text(json.dumps(rules, ensure_ascii=False, indent=2) + "\n")
