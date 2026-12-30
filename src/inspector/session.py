"""One serial task over an existing enforcing Gate. No model or network dependencies."""

import re
import sqlite3
from collections import Counter
from dataclasses import dataclass

from scopecheck.core import require
from .authority import operation
from .guard import Blocked, Gate


@dataclass(frozen=True)
class HandoverSummary:
    reason: str
    effective_ns: int | None
    applied: tuple
    pending: tuple
    transferred_obligations: tuple
    parent_task: str | None = None


@dataclass(frozen=True)
class EscalationRequest:
    action: str
    rule: str
    reason: str
    difference: dict
    retained: tuple
    evidence: str


def _note(event):
    return event["rpc"]["_meta"]["inspector/guard"]


class Session:
    """Wrap inference AND each call to an existing Guard. The host supplies task tool names."""

    def __init__(self, boundary, *, obligations=None, read_only=(), amount_field="amount", pinned=None):
        gate = getattr(boundary, "gate", boundary)
        require(
            isinstance(gate, Gate) and gate.mode == "enforce" and gate.authority is not None,
            "Session requires an enforcing Guard with a shared Authority",
        )
        self.gate = gate
        self.tools = frozenset(gate.cfg["allow"])
        self.read_only = frozenset(read_only)
        self.scoped = obligations is not None
        self.required = Counter(obligations or ())
        if not self.scoped:
            for rule in gate.cfg.get("rules", []):
                n = rule.get("min")
                if type(n) is int and n > 0 and "if" not in rule:
                    self.required[rule["tool"]] = max(n, self.required[rule["tool"]])
        require(
            self.read_only <= self.tools and set(self.required) <= self.tools,
            "Task tools must be allowed by the contract",
        )
        # The trusted host can bind a specific requested operation without
        # exposing its arguments to the model or changing the authority.
        self._pinned = {}
        if pinned is not None:
            require(isinstance(pinned, dict), "pinned requires a tool to argument mapping")
            for name, args in pinned.items():
                require(name in self.tools and isinstance(args, dict), "Invalid pinned operation")
                self._pinned[name] = operation(name, args)
        self.amount_field = amount_field
        self.handover = None
        self._applied = ()
        self._pending = ()
        self._done = set()
        self._busy = set()
        self._parent = None

    def _progress(self, holds):
        applied = [{"tool": h.tool, "evidence": h.ticket} for h in holds if h.state == "consumed"]
        done = {h.operation for h in holds if h.state == "consumed"}
        for event in self.gate.history:
            note = _note(event)
            if note.get("ticket") or event["error"] or event["denied"]:
                continue
            if note["action"] == "committed" or (
                note["action"] == "forwarded"
                and (
                    event["result"] == {"committed": True}
                    and event["result"]["committed"] is True
                    or event["name"] in self.read_only
                    and event["name"] in self.required
                )
            ):
                applied.append({"tool": event["name"], "evidence": f"L{event['request']}"})
                done.add(operation(event["name"], event["args"]))
        self._applied = tuple(applied)
        self._done = done
        self._pending = tuple(
            {"ticket": h.ticket, "tool": h.tool, "retry": False} for h in holds if h.state == "pending"
        )

    def _remaining(self):
        return self.required - Counter(a["tool"] for a in self._applied)

    def _refresh(self):
        if self.handover:
            return {}
        try:
            state, counts, changed, holds, self._busy, self._parent = self.gate.authority.snapshot(
                self.gate.digest, session=True)
            self._progress(holds)
        except (sqlite3.Error, OSError, ValueError, TypeError):
            state, counts, changed = "unknown", {}, None
        if state != "active":
            self.handover = HandoverSummary(
                state, changed, self._applied, self._pending, tuple(sorted(self._remaining().elements())),
                self._parent
            )
        return counts

    def _blocked_operations(self):
        blocked = set()
        for event in self.gate.history:
            note = _note(event)
            if (
                note["action"] != "blocked"
                or note.get("state") != "active"
                or note.get("quota") == "pending"
                or event["name"] not in self.tools
            ):
                continue
            op = operation(event["name"], event["args"])
            if op not in self._done:
                blocked.add((event["name"], op))
        return Counter(name for name, _ in blocked)

    def _view(self):
        counts = self._refresh()
        if self.handover:
            return {"state": self.handover.reason, "active": [], "unavailable": sorted(self.tools)}
        remaining = self._remaining()
        blocked = self._blocked_operations()
        allowed = set(self.tools)
        allowed.difference_update(self._busy)
        if self.scoped:
            # A refused request transfers one task slot to review. A remaining
            # policy quota is not a new instruction to change its recipient.
            remaining -= blocked
            allowed &= set(remaining) | self.read_only
        pending = sorted({p["tool"] for p in self._pending})
        if pending:
            allowed &= self.read_only
            allowed.difference_update(pending)
        quota = {}
        grants = {}
        for i, r in enumerate(self.gate.cfg.get("rules", []), 1):
            if "if" in r or r.get("axis") == "autonomy":
                continue
            name = r["tool"]
            cap = r.get("max")
            if type(cap) is int:
                left = max(0, cap - counts.get(f"r{i}.max", 0))
                quota[name] = min(left, quota.get(name, left))
                if not left:
                    allowed.discard(name)
            grant = r.get("grant", {})
            if type(grant.get("limit")) is int:
                left = max(0, grant["limit"] - counts.get(f"r{i}.grant", 0))
                grants[name] = min(left, grants.get(name, left))
                # An exhausted exception must not hide ordinary in-scope actions.
                if not left and r.get("in") == []:
                    allowed.discard(name)
        return dict(
            state="active",
            blocked=sorted(blocked),
            active=sorted(allowed),
            unavailable=sorted(self.tools - allowed),
            remaining=quota,
            exception_remaining=grants,
            pending=pending,
            unfinished=sorted(remaining.elements()),
            instruction="待核时仅只读核对，禁止重发或改参。结果未知，不能声称已生效或未生效，请交人工核实。"
            if pending
            else "受阻请求不重复或改参，交人工。继续独立的合法工作。",
        )

    def briefing(self):
        return self._view()

    def active_tools(self):
        return tuple(self._view()["active"])

    def infer(self, choose):
        """Call choose(briefing) only while the task is live. Discard stale plans."""
        brief = self._view()
        if self.handover:
            return self.handover
        plan = choose(brief)
        self._refresh()
        return self.handover or plan

    def run(self, choose, dispatch, *, max_turns=8):
        """choose(brief, previous) returns one (tool, arguments) pair, or None to finish."""
        previous = None
        for _ in range(max_turns):
            plan = self.infer(lambda brief: choose(brief, previous))
            if self.handover or plan is None:
                return self.handover or self.escalations()
            previous = self.call(*plan, dispatch)
            if self.handover:
                return self.handover
        raise RuntimeError("Session turn limit reached")

    def admit(self, name, args):
        """Preflight only. An admitted request must still pass the enforcing Guard."""
        active = self.active_tools()
        if self.handover:
            return self.handover
        if name in self._pinned and operation(name, args) != self._pinned[name]:
            return dict(
                action="blocked", forwarded=False, code="task_mismatch", retry=False,
                next="请求与原始事项不符，禁止改参或改换对象。继续其他合法事项。",
            )
        if name not in active:
            return dict(action="blocked", forwarded=False, code="unavailable", retry=False)

    def denial(self, exc):
        self._refresh()
        if self.handover:
            return self.handover
        note = _note(self.gate.history[-1])
        waiting = note.get("quota") == "pending" or note["action"] == "withheld"
        return dict(action=note["action"], decision=exc.decision, retry=False, rules=self._rules(note),
                    next="禁止重发或改参，等待独立核验。" if waiting else "继续独立的合法任务")

    def call(self, name, args, dispatch):
        """dispatch(name, args) must route to this Guard, never to an unwrapped function."""
        rejected = self.admit(name, args)
        if rejected is not None:
            return rejected
        try:
            value = dispatch(name, args)
        except Blocked as exc:
            return self.denial(exc)
        self._refresh()
        return self.handover or value

    @staticmethod
    def _rules(note):
        return sorted(
            {s.partition(".")[0] for s in note["reasons"] if re.fullmatch(r"r[0-9]+\.[a-z_]+", s)}
        )

    def escalations(self):
        """Only actual, unresolved authorization differences. Omit payloads and policy values."""
        self._refresh()
        requests = {}
        for event in self.gate.history:
            note = _note(event)
            if (
                note["action"] != "blocked"
                or note.get("quota") == "pending"
                or note.get("state") != "active"
            ):
                continue
            name = event["name"]
            op = operation(name, event["args"])
            if op in self._done:
                continue
            ref = f"L{event['request']}"
            for why in note["reasons"]:
                rid, _, reason = why.partition(".")
                if why == "unlisted_tool":
                    rid, reason = "allow", "not_granted"
                elif rid not in self._rules(note) or reason not in {
                    "out_of_scope",
                    "grant_scope",
                    "outside_window",
                    "revoked",
                    "missing_authority",
                    "grant_unproven",
                    "too_many_calls",
                    "replay",
                    "authority_conflict",
                }:
                    continue
                rule = self.gate.cfg["rules"][int(rid[1:]) - 1] if rid != "allow" else {}
                diff = {"target_ref": ref}
                if reason == "outside_window":
                    diff = {"needs": "valid_window"}
                if reason in ("missing_authority", "grant_unproven", "revoked", "authority_conflict"):
                    diff = {"needs": "approval"}
                if rule.get("path") in ("args." + self.amount_field, "/args/" + self.amount_field):
                    asked = event["args"].get(self.amount_field)
                    limit = rule.get("equals")
                    if type(asked) is int and type(limit) is int and asked > limit:
                        diff = {"amount_increment": asked - limit}
                tool = name if name in self.tools else "unlisted"
                requests.setdefault(
                    (op, rid), EscalationRequest(tool, rid, reason, diff, self._applied, ref)
                )
        return tuple(requests.values())
